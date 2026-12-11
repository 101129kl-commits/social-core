"""Persistent Chromium context — one profile dir per identity, kept alive
between runs (research Route B minimum viable setup: real cookies/localStorage
accumulate; datr survives, session reused, never re-auth per run)."""

import threading

# ONE sync Playwright instance per process, reference-counted. Playwright's
# sync API allows a single live instance: a second start() while the first
# runs fails with "It looks like you are using Playwright Sync API inside
# the asyncio loop" (measured live 2026-12-11: a mode-A round reads through
# <identity>-read and writes through <identity>, two BrowserSessions, and
# the writer's start always lost). Multiple persistent contexts on the one
# shared instance are the supported shape — one context per profile dir.
_PW_LOCK = threading.Lock()
_PW = None
_PW_REFS = 0


def _acquire_pw():
    global _PW, _PW_REFS
    with _PW_LOCK:
        if _PW is None:
            from playwright.sync_api import sync_playwright
            _PW = sync_playwright().start()
        _PW_REFS += 1
        return _PW


def _release_pw(pw):
    global _PW, _PW_REFS
    with _PW_LOCK:
        if pw is not None and pw is _PW:
            _PW_REFS -= 1
            if _PW_REFS <= 0:
                _PW, _PW_REFS = None, 0
                pw.stop()


class BrowserSession:
    def __init__(self, cfg, headless=None):
        self.cfg = cfg
        self.headless = cfg.headless if headless is None else headless
        self._pw = None
        self.context = None
        self._page = None

    def start(self):
        self._pw = _acquire_pw()
        try:
            chromium = self._pw.chromium
            launch_kwargs = dict(
                user_data_dir=self.cfg.user_data_dir,
                headless=self.headless,
                locale=self.cfg.locale,
                timezone_id=self.cfg.timezone,   # coherent locale: tz == proxy region
                viewport={"width": 1366, "height": 768},
                ignore_default_args=["--enable-automation"],
                # cap the persistent profile's disk cache: months of
                # patrols otherwise grow it without bound
                args=["--disk-cache-size=268435456"],
            )
            if self.cfg.channel:
                launch_kwargs["channel"] = self.cfg.channel
            self.context = chromium.launch_persistent_context(**launch_kwargs)
            self.context.set_default_timeout(30000)
        except Exception:
            pw, self._pw = self._pw, None
            _release_pw(pw)
            raise
        return self

    def page(self):
        if self._page is None or self._page.is_closed():
            self._page = (self.context.pages[0] if self.context.pages
                          else self.context.new_page())
        return self._page

    def stop(self):
        ctx, self.context = self.context, None
        self._page = None
        try:
            if ctx:
                ctx.close()
        finally:
            if self._pw is not None:
                pw, self._pw = self._pw, None
                _release_pw(pw)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
