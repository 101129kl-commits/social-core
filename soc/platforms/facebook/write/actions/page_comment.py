"""Comment on a Page/Group post at its permalink URL.

payload: {"url": post permalink, "text": ..., "force": bool}
Selector keys: post_comment_open (optional), post_comment_composer,
post_comment_submit (optional; Enter is the fallback).
"""

from ...browser.driver import human_input as hi
from .base import (navigate, open_composer, verify_visible,
                   write_and_submit)


def run(page, payload, sel, rng):
    navigate(page, payload["url"], rng)
    open_composer(page, sel, rng, "post_comment_open",
                  "post_comment_composer")
    text = payload["text"]
    write_and_submit(page, sel, rng, "post_comment_composer",
                     "post_comment_submit", text)
    if not verify_visible(page, text):
        return "unverified"
    return "ok"
