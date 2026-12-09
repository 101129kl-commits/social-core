"""In-process collection: the mode C entry point.

Mode A runs the scraper as its own process (`sites.facebook.FacebookEngine.run`
launches Chromium against the scraper's read profile). Mode C has exactly one
browser, owned by the core, so the engine must not launch one: `collect()`
takes the already-open Playwright `context` and `page` and drives the same
engine on them.

Nothing here decides tempo, scope or consent — those stay in the core
(`pacer`, `writers`, `consent`). This module is deliberately a thin adapter so
the merged engine keeps working the way it was written:

    result = collect(ctx, page, {"task_1": ["keyword"]},
                     out_dir=paths.platform_state("facebook") / "scrape",
                     db_path=paths.platform_state("facebook") / "scraper.db",
                     plan=cfg.account_plan)
    result["posts"]      # list[scraper.models.Post], depth already filled
    result["groups"]     # list[dict], the containers seen
    result["db"]         # write_db()'s bookkeeping, only when db_path was given

The rows are the scraper's `Post` shape. Converting them to the core's read
rows (absolute `ts`, freshness, `DbReader`) is `db_writer.py`'s job, and it is
opt-in here: `raw.jsonl` is still written by the engine either way, so a
caller that only wants the JSONL gets exactly what it got before.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from .sites.facebook import FacebookEngine

#: Engine options with the scraper's own defaults (`params.yaml` GLOBAL_DEFAULTS
#: and TASK_DEFAULTS). `search_url` comes from the engine class so there is one
#: copy of Facebook's search grammar.
DEFAULTS = {
    "search_url": FacebookEngine.default_search_url,
    "storage_state": None,
    "headed": False,
    "no_hover": False,
    "clear_empty_url": False,
    "debug": False,
    "render_only": False,
    "min_delay": 6.0,
    "max_delay": 15.0,
    "max_scrolls": 6,
    "max_posts": 20,
    "max_depth": 2,
    "max_comments": 40,
    "window_index": 0,
}


def options(**overrides) -> SimpleNamespace:
    """Engine options, with unknown names refused.

    `params.yaml` already refuses an unknown key; the in-process path must not
    be the one place where a typo becomes a silently ignored default.
    """
    unknown = sorted(set(overrides) - set(DEFAULTS))
    if unknown:
        raise TypeError(f"unknown scraper option(s): {', '.join(unknown)}")
    return SimpleNamespace(**{**DEFAULTS, **overrides})


def collect(ctx, page, topics, *, out_dir, opts=None, engine=None,
            db_path=None, plan=None, cadence_s=None, started_at=None):
    """Run the engine on an existing browser; return the collected rows.

    `ctx` is the Playwright BrowserContext (the engine opens post pages from
    it), `page` the page the core already has open. `topics` is the scraper's
    `{topic: [query, ...]}` mapping. The engine writes `raw.jsonl` and
    `groups.jsonl` under `out_dir`, same as a standalone run, so the DB writer
    has one file format to read in both modes.

    `db_path` additionally writes the contract-v1 `scraper.db` (see
    `db_writer.write_db`); `plan` is the core's resolved `AccountPlan`, which
    is where the mode, identity and `collected_by` come from — this path is
    mode C by construction (the core owns the browser), so a caller without a
    plan still gets `collected_by="core-collect"` rather than a guess.
    Nothing else about the return value changes.
    """
    if not topics:
        raise ValueError("collect() needs at least one topic")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    eng = engine or FacebookEngine(opts or options(), out)

    for topic, queries in topics.items():
        for query in queries:
            eng.crawl_query(page, topic, query)
            # depth >= 1 enters the post page; enrich_pending is a no-op
            # otherwise, so it is safe to call unconditionally.
            eng.enrich_pending(ctx, topic)

    result = {"posts": eng.kept_posts(),
              "groups": list(eng.groups.values()),
              "out_dir": str(out),
              "topics": list(topics)}
    if db_path:
        from .db_writer import COLLECTED_BY, write_db
        result["db"] = write_db(result["posts"], db_path, plan=plan,
                                collected_by=COLLECTED_BY["C"],
                                cadence_s=cadence_s, started_at=started_at)
    return result
