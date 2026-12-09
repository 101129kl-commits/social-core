"""Shared UI primitives for the action modules."""

import re
import time

from soc.core.providers.base import Blocked, NeedsHuman
from ...browser.driver import human_input as hi
from ...browser.driver.selectors import get_sel
from ...browser.driver.session import guard_page


def navigate(page, url, rng):
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(rng.randint(1200, 3200))
    hi.apply_scroll(page, rng)
    page.wait_for_timeout(rng.randint(400, 1500))
    # The single tripwire that turns "FB answered with a checkpoint, a block
    # banner or a login wall" into a STOP. Without it those pages look like
    # missing selectors, the retry ladder burns its three attempts on them and
    # then drops the action ??i.e. the tool keeps poking a session that is
    # already being questioned, which is how a checkpoint becomes a ban.
    # Every read and every write navigates through here, so one call covers
    # the whole surface (soc/platforms/facebook/providers/browser/driver/session.py:54).
    guard_page(page, NeedsHuman, Blocked)


def open_composer(page, sel, rng, open_key, composer_key):
    """Click the placeholder/button that opens the real textbox."""
    opener = get_sel(sel, open_key, optional=True)
    if opener:
        loc = page.locator(opener).first
        loc.scroll_into_view_if_needed()
        box = loc.bounding_box()
        if box:
            hi.apply_click(page, box, rng)
        else:
            loc.click()
        page.wait_for_timeout(rng.randint(600, 1800))
    composer = page.locator(get_sel(sel, composer_key)).first
    composer.scroll_into_view_if_needed()
    composer.click()
    page.wait_for_timeout(rng.randint(300, 900))
    return composer


def write_and_submit(page, sel, rng, composer_key, submit_key, text):
    composer = page.locator(get_sel(sel, composer_key)).first
    composer.click()
    hi.apply_focus_blur(page, rng)
    hi.apply_type(page, text, rng)
    page.wait_for_timeout(rng.randint(300, 900))
    submit = get_sel(sel, submit_key, optional=True)
    if submit:
        btn = page.locator(submit).first
        box = btn.bounding_box()
        if box:
            hi.apply_click(page, box, rng)
        else:
            btn.click()
    else:
        page.keyboard.press("Enter")


def verify_visible(page, text, timeout_ms=20000):
    """The sent text should appear in the DOM. Never trust a click blindly."""
    probe = re.sub(r"\s+", " ", text)[:40].strip()
    deadline = time.time() + timeout_ms / 1000
    while time.time() < deadline:
        body = page.locator("body").inner_text(timeout=5000)
        if probe and re.sub(r"\s+", " ", body) .find(probe) != -1:
            return True
        page.wait_for_timeout(800)
    return False
