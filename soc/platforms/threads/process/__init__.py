"""Threads processing layer.

    post_row(raw)      one canonical ``post`` row
    comment_rows(post) flat canonical ``comment`` rows, parent in ``marker``
    normalize(row)     any provider row -> canonical, through the generic mapper

No network, no Playwright: this is data shaping, and the tests exercise it with
plain dicts.
"""

from .rows import comment_rows, normalize, post_row, rows_for

PROVIDERS = {}          # processing is not a bindable provider

__all__ = ["PROVIDERS", "comment_rows", "normalize", "post_row", "rows_for"]
