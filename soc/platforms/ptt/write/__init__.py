"""PTT write side.

One provider: `ptt` (PyPtt). It shares `ptt.session` with the reader, so
the failure tables and the login are one implementation, and it owns the
read-back that decides whether a send may be retried.
"""

PROVIDERS = {
    "ptt": "soc.platforms.ptt.write.publish:PttWriter",
}

__all__ = ["PROVIDERS"]
