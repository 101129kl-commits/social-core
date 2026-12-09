"""Reply under a specific comment (reply link near the target comment).

payload: {"url": permalink-of-comment, "text": ..., "reply_marker":
optional substring of the comment being replied to}
Selector keys: reply_link (near comment), reply_composer optional (falls
back to post_comment_composer), reply_submit optional.
"""

from ...browser.driver import human_input as hi
from ...browser.driver.selectors import get_sel, SelectorMissing
from .base import navigate, verify_visible, write_and_submit


def run(page, payload, sel, rng):
    navigate(page, payload["url"], rng)
    marker = payload.get("reply_marker")
    reply_sel = get_sel(sel, "reply_link")
    root = page
    if marker:
        # scope the reply link to the comment containing the marker text
        root = page.locator("div[role='article']").filter(
            has_text=marker).first
        loc = root.locator(reply_sel).first
    else:
        loc = page.locator(reply_sel).first
    loc.scroll_into_view_if_needed()
    box = loc.bounding_box()
    if box:
        hi.apply_click(page, box, rng)
    else:
        loc.click()
    page.wait_for_timeout(rng.randint(600, 1600))
    composer_key = ("reply_composer" if sel.get("reply_composer")
                    else "post_comment_composer")
    submit_key = "reply_submit" if sel.get("reply_submit") \
        else "post_comment_submit"
    text = payload["text"]
    write_and_submit(page, sel, rng, composer_key, submit_key, text)
    if not verify_visible(page, text):
        return "unverified"
    return "ok"
