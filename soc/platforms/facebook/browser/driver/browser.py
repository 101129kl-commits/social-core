"""Persistent Chromium context — one profile dir per identity, kept alive
between runs (research Route B minimum viable setup: real cookies/localStorage
accumulate; datr survives, session reused, never re-auth per run)."""


class BrowserSession:
    def __init__(self, cfg, headless=None):
        self.cfg = cfg
        self.headless = cfg.headless if headless is None else headless
        self._pw = None
        self.context = None
        self._page = None

    def start(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        chromium = self._pw.chromium
        launch_kwargs = dict(
            user_data_dir=self.cfg.user_data_dir,
            headless=self.headless,
            locale=self.cfg.locale,
            timezone_id=self.cfg.timezone,   # coherent locale: tz == proxy region
            viewport={"width": 1366, "height": 768},
            ignore_default_args=["--enable-automation"],
        )
        if self.cfg.channel:
            launch_kwargs["channel"] = self.cfg.channel
        self.context = chromium.launch_persistent_context(**launch_kwargs)
        self.context.set_default_timeout(30000)
        return self

    def page(self):
        if self._page is None or self._page.is_closed():
            self._page = (self.context.pages[0] if self.context.pages
                          else self.context.new_page())
        return self._page

    def stop(self):
        try:
            if self.context:
                self.context.close()
        finally:
            if self._pw:
                self._pw.stop()
        self.context = None
        self._page = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
