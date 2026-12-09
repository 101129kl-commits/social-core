"""Threads pack — the third platform, with read, write and process from day one.

The rule this pack exists to demonstrate: **a platform is not added until all
three layers exist.**

    read/     fetch rows      — browser provider (Playwright)
    write/    send actions    — browser provider (post / reply)
    process/  shape rows      — canonical rows, timestamps, containers

`tests/test_platform_layers.py` enforces that rule for every registered pack,
and `doctor` prints one row per layer, so a platform that only reads cannot
look finished.

Container grammar (this pack's own, never guessed by the core):

    https://www.threads.net/@alice          -> profile/alice
    https://www.threads.com/@alice/post/…   -> profile/alice
    @alice                                  -> profile/alice
    https://www.threads.net/search?q=%23x   -> tag/x
    #x                                      -> tag/x
    https://www.threads.net/t/Cabc123       -> other/t/cabc123   (not a place)
    https://www.threads.net/                -> other/host:threads.net

A single post is not a container: it is something a profile (or a tag) owns,
so a deep permalink collapses onto its author, exactly as Facebook collapses a
post permalink onto its Page/group.

Status: the container grammar, the row shaping and the provider wiring are
tested offline. The **selectors are unverified against the live site** — there
is no Threads account on this box, and this pack says so in `doctor` instead of
pretending. First live run is the acceptance step for the selectors, not for
the architecture.
"""
import re
from urllib.parse import parse_qs, urlsplit

id = "threads"
display_name = "Threads (threads.net)"
voice = "core"

_PROFILE, _TAG, _OTHER = "profile/", "tag/", "other/"
_PREFIXES = (_PROFILE, _TAG, _OTHER)

CONTAINER_SAMPLES = (
    ("https://www.threads.net/@alice", "profile/alice"),
    ("https://www.threads.com/@alice", "profile/alice"),
    ("https://www.threads.net/@alice/post/Cabc123", "profile/alice"),
    ("@alice", "profile/alice"),
    ("profile/alice", "profile/alice"),
    ("https://www.threads.net/search?q=%23python", "tag/python"),
    ("#python", "tag/python"),
    ("tag/python", "tag/python"),
    ("https://www.threads.net/t/Cabc123", "other/t/cabc123"),
    ("https://www.threads.net/", "other/host:threads.net"),
    ("", ""),
)

_POST_RE = re.compile(r"/(?:@[^/]+/post|t)/([A-Za-z0-9_-]+)")
_HANDLE_RE = re.compile(r"^[A-Za-z0-9._]+$")


def _host(raw):
    host = (urlsplit(raw).netloc or "").lower()
    for lead in ("www.", "m."):
        if host.startswith(lead):
            host = host[len(lead):]
            break
    return host


def container_key(raw):
    """Any Threads target -> the one key the guard, queue and writers share."""
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.startswith(_PREFIXES):
        return s.lower()
    if s.startswith("#"):
        return f"{_TAG}{s[1:].lower()}"
    if s.startswith("@"):
        handle = s[1:].split("/")[0].split("?")[0]
        return f"{_PROFILE}{handle.lower()}" if _HANDLE_RE.match(handle) else f"{_OTHER}{s[1:].lower()}"
    if "://" in s or s.startswith("www.") or s.startswith("threads."):
        url = s if "://" in s else "https://" + s
        parts = urlsplit(url)
        host = _host(url)
        segs = [p for p in (parts.path or "").split("/") if p]
        if host not in ("threads.net", "threads.com", ""):
            return f"{_OTHER}host:{host or '?'}"
        q = parse_qs(parts.query or "")
        if segs and segs[0] == "search" and q.get("q"):
            term = str(q["q"][0]).strip().lstrip("#")
            return f"{_TAG}{term.lower()}" if term else "other/search"
        if segs and segs[0].startswith("@"):
            handle = segs[0][1:]
            return f"{_PROFILE}{handle.lower()}" if _HANDLE_RE.match(handle) else "other/handle"
        if segs and segs[0] == "t":
            return f"{_OTHER}t/{segs[1].lower()}" if len(segs) > 1 else "other/t"
        return f"{_OTHER}host:{host or '?'}"
    if s.startswith("/"):
        return f"{_OTHER}{s.strip('/').lower()}"
    if "/" in s:
        return f"{_OTHER}{s.lower()}"
    return f"{_PROFILE}{s.lower()}" if _HANDLE_RE.match(s) else f"{_OTHER}{s.lower()}"


def classify_container(key):
    k = str(key or "")
    if k.startswith(_PROFILE) and len(k) > len(_PROFILE):
        return {"kind": "profile", "addressable": True}
    if k.startswith(_TAG) and len(k) > len(_TAG):
        return {"kind": "tag", "addressable": True}
    return {"kind": "other", "addressable": False}


def container_prefixes():
    return _PREFIXES


def container_samples():
    return CONTAINER_SAMPLES


def permalink_ids(url):
    """(post shortcode, "") — a reply has no address of its own on Threads."""
    m = _POST_RE.search(str(url or ""))
    return (m.group(1) if m else ""), ""


def bind_names():
    """Threads' own binding vocabulary, additive to the core's."""
    return {"read": ("feed", "comments", "replies", "profile"),
            "write": ("comment", "reply", "post")}


def nouns():
    return {"place": "個人頁", "comment": "回覆", "post": "串文",
            "send_past": "posted", "send_gerund": "posting"}


def _knob_rows():
    from ...core.knobs import INT, SECONDS, pack_knob
    src = "soc/platforms/threads/__init__.py"
    rows = [
        pack_knob("threads", "max_post_chars", INT,
                  "Threads' own ceiling for one 串文. It is the site's number, "
                  "not a style guide: a longer draft is refused by the composer "
                  "rather than trimmed, and a refusal still costs an attempt "
                  "against the account. Wrong-high means the draft is refused "
                  "after it was typed; wrong-low means a post is shortened for "
                  "a limit that is not that tight",
                  guarded=False, unit="characters", default=500, source=src),
        pack_knob("threads", "min_post_gap_s", SECONDS,
                  "the shortest gap this deployment allows itself between two "
                  "Threads writes. Threads does not publish a per-action "
                  "interval, so this is operator policy: too low and a run of "
                  "replies reads as a bot; too high and the queue simply moves "
                  "slower. Guarded, because lowering it makes the box act "
                  "sooner on a site whose limits are not documented",
                  guarded=True, unit="seconds", default=90, source=src),
    ]
    out = {}
    for (sect, key), entry in rows:
        out.setdefault(sect, {})[key] = entry
    return out


def doctor_checks(cfg):
    return [{"name": "threads selectors",
             "ok": True,
             "detail": "shipped defaults; not yet measured on a live account",
             "notes": ["first live run is the selector acceptance step - run "
                       "`soc x-probe --url <profile-or-post>` and correct "
                       "`soc/platforms/threads/browser.py` before trusting "
                       "an empty feed"]}]


class Pack:
    id = id
    display_name = display_name
    voice = voice
    # read + write + process all exist; the selectors are the open item, and
    # `doctor_checks` says so rather than this flag hiding it.
    skeleton = False

    @staticmethod
    def container_key(raw):
        return container_key(raw)

    @staticmethod
    def container_prefixes():
        return container_prefixes()

    @staticmethod
    def classify_container(key):
        return classify_container(key)

    @staticmethod
    def container_samples():
        return container_samples()

    @staticmethod
    def permalink_ids(url):
        return permalink_ids(url)

    @staticmethod
    def bind_names():
        return bind_names()

    @staticmethod
    def nouns():
        return nouns()

    @staticmethod
    def knobs():
        return _knob_rows()

    @staticmethod
    def doctor_checks(cfg):
        return doctor_checks(cfg)

    def verb_login(app, a):
        """The pack's own interactive login (headed window, manual login)."""
        from .browser import login as browser_login

        ctx = app.readers.ctx_for("threads")
        rep = browser_login(ctx, headed=not a.headless)
        ok = bool(rep.get("logged_in"))
        lines = [f"profile: {rep['profile']}",
                 f"logged in: {ok} ({rep.get('url_after', '')})",
                 f"block text: {rep.get('block_text') or '(none)'}",
                 "" if ok else "still not logged in - run the login verb "
                               "without --headless and do it in the window"]
        return rep, lines, (0 if ok else 2)

    def verb_x_probe(app, a):
        """Measure the Threads locators, and say which ones matched nothing."""
        import json

        from .read.browser import probe

        ctx = app.readers.ctx_for("threads")
        rep, path = probe(ctx, a.url, a.out)
        counts = {k: v.get("count", -1) for k, v in rep["selectors"].items()}
        zero = [k for k, n in counts.items() if n == 0]
        lines = ["locator hit counts: " + json.dumps(counts,
                                                     ensure_ascii=False),
                 (f"these matched NOTHING (DOM drift or the wrong page type): "
                  f"{', '.join(zero)}" if zero else "every locator matched"),
                 f"report: {path}"]
        return rep, lines, 0

    def tool_verbs():
        names = ("login", "x-probe")
        return {n: getattr(Pack, "verb_" + n.replace("-", "_"))
                for n in names}
