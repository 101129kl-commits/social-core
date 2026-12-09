"""PTT processing layer.

PTT's own row keys (`board`, `aid`, `date`, `content`, `type`, `ip`) and
its container grammar are the pack's business; `rows.py` turns them into
the canonical row shape. Nothing here logs in or sends.
"""

from .rows import article_row, comment_rows, map_row

PROVIDERS = {}

__all__ = ["PROVIDERS", "article_row", "comment_rows", "map_row"]
