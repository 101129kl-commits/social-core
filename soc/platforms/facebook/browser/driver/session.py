"""Login / checkpoint / temporary-block detection (research §7 decoder).

Pure detectors are unit-tested without a browser; page-level wrappers raise
runner control-flow exceptions so the daemon pauses instead of pushing.
"""

import time

CHECKPOINT_URL_MARKERS = ("/checkpoint", "security/checkpoint", "async/approval")

BLOCK_TEXTS = [
    "you're moving too fast", "you are moving too fast",
    "temporarily blocked", "temporarily unavailable",
    "please slow down", "action blocked",
    "行動太頻繁", "您暫時無法進行", "目前您無法", "操作太快",
]

LOGIN_URL_MARKERS = ("/login", "/relogin", "checkpoint")


def classify_url(url):
    u = (url or "").lower()
    for m in CHECKPOINT_URL_MARKERS:
        if m in u:
            return "checkpoint"
    if "/login" in u or "/relogin" in u or "logout" in u:
        return "logged_out"
    return ""


def find_block_text(page_content):
    low = (page_content or "").lower()
    for t in BLOCK_TEXTS:
        if t.lower() in low:
            return t
    return None


def looks_logged_in(page):
    """Cheap structural check: login form gone + a feed/search exists."""
    try:
        if page.locator('input[name="email"], input#email').count():
            return False
        for sel in ('div[role="main"]', 'div[role="feed"]',
                    '[data-pagelet="Feed"]', '[aria-label*="Your profile"]',
                    'input[aria-label*="Search"]'):
            if page.locator(sel).count():
                return True
    except Exception:
        return False
    return False


def guard_page(page, NeedsHuman, Blocked, time_fn=time.time):
    """Call after navigation: abort the run on checkpoint/login/block."""
    kind = classify_url(page.url)
    if kind == "checkpoint":
        # research §7: a checkpoint means "stop calling; a human must clear
        # it". Blocked rather than NeedsHuman, because the whole IDENTITY is
        # under suspicion, not just this action: the queue parks the account
        # for 24 h (reads included) and the queued action retries on its own
        # once `facebook resume` clears it, instead of being dropped. The reason
        # string is what a human reads in `facebook status`/`facebook risk`, so it has
        # to say what to do next, not just what happened.
        raise Blocked(time_fn() + 24 * 3600,
                      "security checkpoint: FB is asking this session to "
                      "prove it is human. Open the profile by hand, solve "
                      "it, then `facebook resume` (or `facebook login` if it asks "
                      "for credentials)")
    if kind == "logged_out":
        raise NeedsHuman("logged out: run `facebook login` (headed) once")
    # FB also serves the login wall INLINE on the target URL (no redirect):
    # classify_url sees a normal post URL while the body is the login form.
    # The email/password inputs are distinctive enough to call it logged
    # out here, instead of letting the caller burn a 30 s timeout on a
    # composer that will never appear (measured live 2026-12-11: an expired
    # write-profile session reported as "composer never appeared").
    try:
        if page.locator('input[name="email"], input[name="pass"]').count():
            raise NeedsHuman("logged out: run `facebook login` (headed) once")
    except NeedsHuman:
        raise
    except Exception:
        pass
    block = find_block_text(page.content())
    if block:
        # temporary feature block: behavioral velocity -> wait it out
        raise Blocked(time_fn() + 4 * 3600,
                      f"temporary block banner detected: {block!r} "
                      f"(slow down before resuming)")
