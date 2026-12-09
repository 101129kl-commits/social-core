"""Selector lookup for the browser provider — do NOT guess (reply-agent
project lesson: a guessed selector crawler looks alive but silently sends
nothing).

The provider merges the shipped defaults (`selectors_default.py`, versioned
with the code) with `config/selectors.toml`, which may only override keys that
already exist — an unknown key is a typo and `facebook doctor` reports it. Measure
drift with `facebook x-probe <url>` rather than editing at 2am. A missing or empty
selector raises SelectorMissing and the action becomes needs_human instead of
a no-op.
"""


class SelectorMissing(KeyError):
    pass


def get_sel(selectors, key, optional=False):
    value = selectors.get(key, "")
    if not value:
        if optional:
            return None
        raise SelectorMissing(
            f"selector {key!r} resolves to empty — it is either not in the "
            f"shipped defaults or config/selectors.toml overrides it to "
            f"\"\"; measure the current DOM with `facebook x-probe <url>`")
    return value
