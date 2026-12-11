"""Read-side extraction: fetch feed / comments / profile / notifications.

facebook's browser provider runs this in-process (the old tree had a separate CLI
that the army shelled out to and piped JSONL back from), and the rows it
scrapes go through rowmap into the one state DB.

Discipline follows the action modules: each fetch needs its *root* selector,
which ships in selectors_default.py and can only be overridden by
config/selectors.toml — a root that resolves to empty raises SelectorMissing
and the read refuses to run, rather than reporting an empty scrape as "no new
posts". Per-item fields fall back to documented heuristics (first text line =
author, anchor href containing /posts/ = permalink) because FB's DOM nests too
deep to pin every field blind.

Reads are actions too: the read budget gates them, and navigation uses the
same human scroll as writes.
"""

import re

# Root selectors: a fetch with an empty root refuses to run rather than
# scrape nothing successfully. Defaults ship in selectors_default.py.
ROOT_KEYS = {
    "feed": "fetch_feed_root",          # container of post cards on a group/page feed
    "comments": "fetch_comment_root",   # container of comment threads on a post
    "profile": "fetch_profile_root",    # the profile header/intro block
    "notifications": "fetch_notif_root",  # container of notification list items
}
# Optional field overrides (relative to the item element); empty -> heuristic:
FIELD_KEYS = {
    "post_text": "fetch_post_text",
    "post_author": "fetch_post_author",
    "post_href": "fetch_post_href",
    "post_time": "fetch_post_time",
    "comment_text": "fetch_comment_text",
    "comment_author": "fetch_comment_author",
    "comment_href": "fetch_comment_href",
    "comment_time": "fetch_comment_time",
    "more_comments": "fetch_more_comments",   # "View more comments" button
    "profile_name": "fetch_profile_name",
    "profile_bio": "fetch_profile_bio",
    "notif_text": "fetch_notif_text",
    "notif_author": "fetch_notif_author",
    "notif_href": "fetch_notif_href",
}

PERMALINK_MARKERS = ("/posts/", "/posts/10", "/p/", "/photos/", "/videos/",
                     "/notes/", "story_fbid=", "href_composer",
                     # group/notification links take the ?post_id=&comment_id=
                     # form instead of /posts/<id>/ (measured live on
                     # /notifications, 2026-12-11)
                     "post_id=", "comment_id=")


def split_card_text(text):
    """Pure heuristic: FB card innerText -> (author, time_label, body).

    Feed/comment cards usually start with '<author>\\n<time>' or
    '<author> ... <time>' on the first line(s). Best-effort by design;
    AI_1 reads the text anyway, and `raw_text` is shipped alongside so
    nothing is lost when the heuristic misses."""
    lines = [ln.strip() for ln in (text or "").splitlines()]
    lines = [ln for ln in lines if ln]
    author, time_label, body = "", "", ""
    rest = lines[:]
    if rest and len(rest) > 1:
        first = rest[0]
        # "某某文 · 1小時 · 編輯過" style single-line header
        parts = re.split(r"\s*[·•]\s*", first)
        if len(parts) >= 2:
            author = parts[0].strip()
            time_label = " · ".join(p.strip() for p in parts[1:]
                                    if _looks_like_time(p)) or parts[1].strip()
            rest = rest[1:]
        else:
            author = first
            rest = rest[1:]
            if rest and _looks_like_time(rest[0]):
                time_label = rest[0]
                rest = rest[1:]
    body = "\n".join(rest)
    if not body:
        body = "\n".join(lines)  # could not split: keep everything
    return author, time_label, body


_TIME_RE = re.compile(
    r"(分鐘|小時|天|週|月|年|分鐘前|小時前|天前|週前|個月前|年前|"
    r"\d+\s*(m|h|d|w|mo|y)\b|Just now|刚刚|刚刚|minute|hour|day|week)",
    re.IGNORECASE)


def _looks_like_time(s):
    s = (s or "").strip()
    return bool(s) and (bool(_TIME_RE.search(s)) or len(s) <= 12)


def _safe(fn, default=""):
    # None -> default (text fields: get_attribute/inner_text may miss);
    # any other value passes through as-is — count() returns int and the
    # old isinstance(v, str) filter silently turned every count into the
    # default, so fetches collected 0 items on pages that clearly had
    # posts (2026-10-25 debug).
    try:
        v = fn()
        return default if v is None else v
    except Exception:
        return default


def _field(el, sel_value, fallback):
    """el: item locator. If the field selector is configured use it, else
    run the fallback callable (which may itself parse innerText)."""
    if sel_value:
        sub = el.locator(sel_value).first
        got = _safe(lambda: sub.inner_text(timeout=2500))
        if got:
            return got.strip()
    return fallback()


def _href_of(el, sel_value):
    if sel_value:
        loc = el.locator(sel_value).first
        got = _safe(lambda: loc.get_attribute("href"))
        if got:
            return got
    # heuristic: first anchor whose href smells like a permalink
    anchors = el.locator("a[href]")
    n = _safe(lambda: anchors.count(), 0)
    for i in range(int(n or 0)):
        href = _safe(lambda: anchors.nth(i).get_attribute("href"))
        if href and any(m in href for m in PERMALINK_MARKERS):
            return href
    return ""


def collect_items(page, root_sel, limit):
    loc = page.locator(root_sel)
    n = min(int(_safe(lambda: loc.count(), 0)), limit)
    return [loc.nth(i) for i in range(n)]


def _wait_for_root(page, root, timeout_ms=20000):
    """FB hydrates feeds lazily: post cards attach ~10-12 s after
    domcontentloaded (evidence probe 2026-10-25, Page tab). navigate()
    alone waits only ~2-5 s, so fetches collected an empty DOM. Give the
    root selector time to attach; tolerate timeout — collect_items then
    returns [] and the fetch reports empty rather than hanging."""
    _safe(lambda: page.wait_for_selector(root, timeout=timeout_ms,
                                         state="attached"))


def extract_cards(page, items, sel, text_field_key, author_field_key,
                  href_field_key, time_field_key, kind):
    out = []
    for el in items:
        raw = _safe(lambda: el.inner_text(timeout=4000))
        if not raw.strip():
            continue
        author, time_label, body = split_card_text(raw)
        rec = {
            "kind": kind,
            "author": _field(el, sel.get(FIELD_KEYS[author_field_key], ""),
                             lambda: author) or author,
            "time": _field(el, sel.get(FIELD_KEYS[time_field_key], ""),
                           lambda: time_label) or time_label,
            "text": _field(el, sel.get(FIELD_KEYS[text_field_key], ""),
                           lambda: body) or body,
            "url": _href_of(el, sel.get(FIELD_KEYS[href_field_key], "")),
            "raw_text": raw,
        }
        out.append(rec)
    return out


# ------------------------------------------------------------- live fetches --

def fetch_feed(page, sel, rng, url, limit=20, scrolls=3):
    from ..write.actions.base import navigate
    root = sel[ROOT_KEYS["feed"]]
    navigate(page, url, rng)
    _wait_for_root(page, root)
    for _ in range(scrolls):
        from .driver import human_input as hi
        hi.apply_scroll(page, rng)
    items = collect_items(page, root, limit)
    if not items:  # lazy hydration can finish only after scrolling
        page.wait_for_timeout(rng.randint(4000, 7000))
        items = collect_items(page, root, limit)
    recs = extract_cards(page, items, sel, "post_text", "post_author",
                         "post_href", "post_time", "post")
    for r in recs:
        r["container_url"] = url
    return recs


def fetch_comments(page, sel, rng, url, limit=40, more_rounds=2):
    from ..write.actions.base import navigate
    from .driver import human_input as hi
    navigate(page, url, rng)
    root = sel[ROOT_KEYS["comments"]]
    _wait_for_root(page, root)
    more = sel.get(FIELD_KEYS["more_comments"], "")
    for _ in range(more_rounds):
        if not more:
            break
        try:
            btn = page.locator(more).first
            if _safe(lambda: btn.count(), 0) and _safe(lambda: btn.is_visible()):
                box = btn.bounding_box()
                if box:
                    hi.apply_click(page, box, rng)
                else:
                    btn.click()
                page.wait_for_timeout(rng.randint(800, 1800))
        except Exception:
            break
    hi.apply_scroll(page, rng)
    items = collect_items(page, root, limit)
    recs = extract_cards(page, items, sel, "comment_text", "comment_author",
                         "comment_href", "comment_time", "comment")
    for r in recs:
        r["post_url"] = url
    return recs


def fetch_profile(page, sel, rng, url):
    from ..write.actions.base import navigate
    navigate(page, url, rng)
    root = sel[ROOT_KEYS["profile"]]
    head = _safe(lambda: page.locator(root).first.inner_text(timeout=5000))
    name = _safe(lambda: page.title()) or ""
    name_sel = sel.get(FIELD_KEYS["profile_name"], "")
    if name_sel:
        name = _safe(lambda: page.locator(name_sel).first
                     .inner_text(timeout=3000)) or name
    bio = ""
    bio_sel = sel.get(FIELD_KEYS["profile_bio"], "")
    if bio_sel:
        bio = _safe(lambda: page.locator(bio_sel).first
                    .inner_text(timeout=3000))
    return [{"kind": "profile", "url": url, "name": name, "bio": bio,
             "raw_head": head[:3000]}]


def fetch_notifications(page, sel, rng, url, limit=25):
    """Notifications (all kinds; fbarmy filters to replies/mentions).
    2026-11-05: /notifications/replies is dead (page removed); the plain
    /notifications page works and ?filter=replies is ignored."""
    from ..write.actions.base import navigate
    navigate(page, url or "https://www.facebook.com/notifications",
             rng)
    root = sel[ROOT_KEYS["notifications"]]
    _wait_for_root(page, root)
    items = collect_items(page, root, limit)
    recs = extract_cards(page, items, sel, "notif_text", "notif_author",
                         "notif_href", "notif_href", "notification")
    # Normalize the unread marker FB prefixes notification text with
    # ("未讀林佳澄在…提及你。"): left alone it lands in the author slot or
    # splits one notification into two differently-keyed rows that dedup
    # cannot collapse (measured live 2026-12-11: the same mention opened
    # two triage orders, author "" and author "未讀"). The actor name is
    # recoverable from the sentence itself.
    for r in recs:
        t = re.sub(r"^未讀\s*", "", r.get("text") or "")
        a = (r.get("author") or "").strip()
        if a in ("", "未讀", "已讀") or a.startswith("未讀"):
            m = re.search(r"([^\s·，。]{2,24}?)在[^。]*?"
                          r"(?:提及你|回覆了你的留言|回覆你的留言)", t)
            if m:
                a = re.sub(r"^(未讀|已讀)\s*", "", m.group(1)).strip()
        r["text"] = t
        if a:
            r["author"] = a
    # The page shows ALL notification kinds; keep only reply/mention-like
    # rows (text hint, or a permalink carrying comment_id). Welcome /
    # friend-suggestion rows would otherwise become junk events in fbarmy.
    hint = re.compile(r"提到|留言|回覆|回复|repl|mention|comment|tagged",
                      re.I)
    return [r for r in recs
            if hint.search(r.get("text") or "")
            or "comment_id" in (r.get("url") or "")]
