"""Facebook read side.

This package is the *only* place a Facebook read provider is built. The core
binds a purpose (`[read] feed = browser`) and `providers.build("read", ...)`
resolves the name through `PROVIDERS` below; nothing here can send.

Layers (the platform contract, enforced by `tests/test_platform_layers.py`):

    read/     fetching rows  — browser (Playwright) and api (Graph)
    write/    sending actions — browser (comment/reply/post) and api
    process/  turning rows into the canonical shape (ts, container, tags)

`scraper/` is the merged pySocialMediaScrapper engine: a read-side crawler that
can run as its own process (mode A) or in-process on the core's browser
(mode C). It writes the scraper's own `Post` rows; `process/rows.py` converts
them, and `scraper/db_writer.py` / `scraper/db_reader.py` are the two halves of
contract v1: the engine's run becomes `scraper.db`, and `db_facebook` reads it
back with no browser at all (mode C's `collect → patrol → drain`).
"""

PROVIDERS = {
    "browser": "soc.platforms.facebook.read.browser:BrowserReader",
    "api": "soc.platforms.facebook.read.api:ApiReader",
    # The DB reader: same read protocol, no Chromium. `tests/test_platform_layers.py`
    # requires every bindable name a pack ships to appear in this table, and the
    # entry point in pyproject.toml is its installed twin.
    "db_facebook": "soc.platforms.facebook.read.scraper.db_reader:DbReader",
}

__all__ = ["PROVIDERS"]
