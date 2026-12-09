"""Facebook read engine, merged from `pySocialMediaScrapper`.

What moved, and what did not
----------------------------
`pySocialMediaScrapper` was a standalone crawler: `main.py` + `core/` (models,
params, tree) + `sites/` (one engine per site). The merge keeps the part that
is genuinely Facebook's — the engine that walks a feed and a comment thread —
and drops the part the core already owns: the CLI, the task runner, the
parallel-window scheduler and the per-site registry for PTT/Threads (social-core
has its own `soc/platforms/ptt` pack).

Import fixes made by the merge (the only code changes to the moved files):

    from core.models import ...   ->  from ..models import ...
    from sites.base import ...    ->  from .base import ...
    from sites import SITES       ->  from .sites import SITES

`sites/__init__.py` now registers only `facebook`, because that is the only
engine this package ships.

How it is used
--------------
Two entry points, one behaviour:

* mode A — the scraper runs as its own process (cron / one-shot) against its
  own persistent read profile, and writes `scraper.db`;
* mode C — the core calls `run_topics()` in-process on the shared browser
  session and writes the same `scraper.db`.

`run_topics()` is the adapter that exists for mode C: it takes an already-open
Playwright `page`/`context` instead of launching a browser, so the core's one
identity is the only identity. Everything below it is the engine as it was.

The row contract (ts as an absolute epoch, one deep row per post, comments as
flat rows, freshness owned by the reader) is `CONTRACT-v0.md` in the spike and
§5 of `MERGE-PLAN.md`; the engine here still emits the scraper's `Post` shape
and the adapter converts it.
"""

from .models import NO_GROUP, Post, norm_hash, slug

__all__ = ["NO_GROUP", "Post", "norm_hash", "slug"]
