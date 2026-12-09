"""Threads write side.

One provider, write-only: `threads` (Playwright). Registered in the
`soc.writers` entry-point group and in the core's `BUILTIN` table, so a
deployment binds `[write] comment = "threads"` (or `reply`, `post`).

It can only send; fetching is `threads.read`.
"""

PROVIDERS = {
    "threads": "soc.platforms.threads.write.browser:ThreadsWriter",
}

__all__ = ["PROVIDERS"]
