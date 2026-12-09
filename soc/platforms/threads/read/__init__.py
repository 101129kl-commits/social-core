"""Threads read side.

One provider, read-only: `threads` (Playwright). It is registered under the
`soc.readers` entry-point group and in the core's `BUILTIN` table, so a
deployment binds `[read] feed = "threads"` and nothing else has to change.

The provider can only read; sending is `threads.write`.
"""

PROVIDERS = {
    "threads": "soc.platforms.threads.read.browser:ThreadsReader",
}

__all__ = ["PROVIDERS"]
