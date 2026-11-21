"""Container keys — the scope guard lives in the core, not in a provider.

One normalised key identifies where an action happens, so the same event
can be sent by any writer (browser URL or Graph id) and the guard never
has to care which provider is plugged in.

    groups/<gid>            joined/owned group
    page/<handle>           Page / vanity URL
    profile/<numeric_id>    profile.php?id=... or a numeric first segment
    pages/<numeric_id>      /pages/<Name>/<id>/...
    other/<section>         site sections — never auto-allowed
    home                    facebook.com with no path
"""

import re
from urllib.parse import parse_qs, urlsplit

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
})

KEY_PREFIXES = ("groups/", "page/", "profile/", "pages/", "other/")


def container_key(url):
    """Any FB URL (or bare handle/id, or an existing key) -> container key.

    Deep permalinks collapse onto their container: /maxfoodfun/posts/x ->
    page/maxfoodfun. Site sections (feed/watch/...) never become a
    container, so they can never be auto-allowed by a broad entry.
    """
    if not url:
        return ""
    raw = str(url).strip()
    if not raw.startswith(("groups/", "page/", "profile/", "pages/",
                           "other/")) and "://" not in raw and \
            not raw.startswith("/"):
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


def permalink_id(url):
    """Best-effort Graph-ish id from a permalink/notification URL.

    Carries both ids when a notification anchor has them
    (comment_id + reply_comment_id), so the api writer can reply without
    ever seeing a URL. Returns (post_or_object_id, comment_id)."""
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
