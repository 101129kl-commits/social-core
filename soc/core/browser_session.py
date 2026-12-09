"""One BrowserSession per profile directory, reference-counted.

Why this exists
---------------
`Readers` and `Writers` each build their own provider object, and each
`_Browser` instance owns its own `_sess`. With the default config both bind
`browser`, so a round that reads and then writes tries to launch
`launch_persistent_context(user_data_dir=...)` twice on the same directory.
Chromium's process singleton makes the second launch fail. Mode C is the
explicit version of the fix: one process, one profile, one session, shared.

The registry is intentionally small and dependency-free so it can live in
`soc/core/browser_session.py` and be unit-tested without Playwright. The
factory is injected, which is also how the tests use a fake session.

Mode A does not need the registry in the core (the scraper is a separate
process with its own read profile); it still benefits from it inside the
scraper, where a task may read several containers in one run.
"""

from __future__ import annotations

import threading
from pathlib import Path


class SessionRegistry:
    """`acquire()` returns the same object until the last `release()`."""

    def __init__(self, factory=None):
        if factory is not None and not callable(factory):
            raise TypeError("factory must be callable(profile_key) -> session")
        self._factory = factory
        self._lock = threading.RLock()
        self._sessions = {}
        self._refs = {}

    @staticmethod
    def key(profile_dir) -> str:
        return str(Path(profile_dir).resolve())

    def acquire(self, profile_dir, factory=None):
        key = self.key(profile_dir)
        with self._lock:
            if key not in self._sessions:
                make = factory or self._factory
                if not callable(make):
                    raise TypeError(
                        "first acquire() needs a callable factory")
                self._sessions[key] = make(key)
                self._refs[key] = 0
            self._refs[key] += 1
            return self._sessions[key]

    def release(self, profile_dir) -> bool:
        """Drop one reference; returns True when the session was stopped."""
        key = self.key(profile_dir)
        with self._lock:
            if key not in self._sessions:
                return False
            self._refs[key] -= 1
            if self._refs[key] > 0:
                return False
            session = self._sessions.pop(key)
            self._refs.pop(key, None)
        _stop(session)
        return True

    def close_all(self) -> int:
        """Stop every session (App.close / interpreter shutdown)."""
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
            self._refs.clear()
        for session in sessions:
            _stop(session)
        return len(sessions)

    def active(self) -> dict:
        """profile key -> reference count, for doctor/status and tests."""
        with self._lock:
            return dict(self._refs)


def _stop(session) -> None:
    for name in ("stop", "close"):
        fn = getattr(session, name, None)
        if callable(fn):
            try:
                fn()
            except Exception:
                # Closing is best-effort; App.close() already has the same
                # rule. A failed close must not mask the round's result.
                pass
            return


# Process-wide registry: one BrowserSession per profile directory, shared by
# every provider in this process. The factory is supplied on the first
# acquire, because the launch config (headless/locale/timezone) belongs to the
# caller, not to the registry.
_REGISTRY = SessionRegistry()


def get_session(profile_dir, factory):
    """Acquire the process-wide session for `profile_dir`."""
    return _REGISTRY.acquire(profile_dir, factory)


def release_session(profile_dir) -> bool:
    """Drop one reference; the last one stops the session."""
    return _REGISTRY.release(profile_dir)


def close_all_sessions() -> int:
    return _REGISTRY.close_all()


def active_sessions() -> dict:
    return _REGISTRY.active()
