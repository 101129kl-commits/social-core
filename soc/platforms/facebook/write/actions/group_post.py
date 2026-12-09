"""Create a text post inside a joined Group.

payload: {"url": group feed url, "text": ..., }
Selector keys: group_composer_open (optional), group_composer_textbox,
group_post_submit. FB opens a dialog: the textbox key must point at the
dialog's textbox (fill from probe/codegen).
"""

from ...browser.driver import human_input as hi
from ...browser.driver.selectors import get_sel
from .base import (navigate, open_composer, verify_visible,
                   write_and_submit)


def run(page, payload, sel, rng):
    navigate(page, payload["url"], rng)
    open_composer(page, sel, rng, "group_composer_open",
                  "group_composer_textbox")
    text = payload["text"]
    write_and_submit(page, sel, rng, "group_composer_textbox",
                     "group_post_submit", text)
    page.wait_for_timeout(rng.randint(1500, 4000))
    if not verify_visible(page, text):
        return "unverified"
    return "ok"
