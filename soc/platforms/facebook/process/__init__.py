"""Facebook processing layer.

Three verbs, one job each:

    post_row(post)      one canonical `post` row (deep body when present)
    comment_rows(post)  flat canonical `comment` rows, parent in `marker`
    normalize(row)      any provider row -> canonical, through the generic mapper

The layer is deliberately importable without Playwright: it is data shaping,
and the tests exercise it with plain dicts. `tree.py` (the scraper's hierarchy
printer) lives here too, because building a topic > container > post tree is
processing, not fetching.
"""

from .rows import comment_rows, normalize, post_row, rows_for

PROVIDERS = {}          # processing is not a bindable provider

__all__ = ["PROVIDERS", "comment_rows", "normalize", "post_row", "rows_for"]
