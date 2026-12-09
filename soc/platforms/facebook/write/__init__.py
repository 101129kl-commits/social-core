"""Facebook write side.

The only place a Facebook write provider is built. A purpose bound to `browser`
or `api` resolves through `PROVIDERS`; every provider here declares what it can
send and refuses the rest (`WriteUnsupported`), never faking success.

The browser actions live in `write/actions/` and share the human-input driver
with the read side (`facebook.browser.driver`), so the typing habits are one
implementation rather than two that drift.
"""

PROVIDERS = {
    "browser": "soc.platforms.facebook.write.browser:BrowserWriter",
    "api": "soc.platforms.facebook.write.api:ApiWriter",
}

__all__ = ["PROVIDERS"]
