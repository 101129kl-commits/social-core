"""Provider registry: how a new data source gets plugged in.

Built-ins ship inside this distribution; third parties register the same
entry-point groups in their own pyproject.toml:

    [project.entry-points."soc.readers"]
    apify = "myfb2.apify:ApifyReader"
    [project.entry-points."soc.writers"]
    queueit = "myfb2.queueit:QueueitWriter"

No core code changes. A name that resolves to nothing is a loud error
(ProviderError) — the core never silently falls back to another provider,
because a silent substitution is how "read from the API" quietly becomes
"a browser that never logs in".
"""

import importlib

from .base import (KINDS_WRITE, PURPOSES_READ, Blocked, Ctx, NeedsHuman,
                   Permanent, ProviderError, ReadBudgetExhausted,
                   ReadUnavailable, RetryLater, SelectorDrift, SendResult,
                   Target, WriteUnsupported, canonical)

GROUP = {"read": "soc.readers", "write": "soc.writers",
         "notify": "soc.notifiers"}
# The distribution this repo grew out of published these group names; a
# third-party provider installed against the old name keeps working (a name
# found in both spells itself once, and the new group wins).
LEGACY_GROUPS = {"read": "fb2.readers", "write": "fb2.writers",
                 "notify": "fb2.notifiers"}

# Providers live in platform packs now: the core knows the *names* it ships
# with, never what a Playwright page or a Graph id is.
BUILTIN = {
    "read": {
        "fake": "soc.platforms.fake.providers:FakeReader",
        "file_import": "soc.platforms.fake.file_import:FileImportReader",
        "browser": "soc.platforms.facebook.providers.browser:BrowserReader",
        "api": "soc.platforms.facebook.providers.api:ApiReader",
    },
    "write": {
        "fake": "soc.platforms.fake.providers:FakeWriter",
        "browser": "soc.platforms.facebook.providers.browser:BrowserWriter",
        "api": "soc.platforms.facebook.providers.api:ApiWriter",
    },
    "notify": {
        "json": "soc.core.notify:JsonNotifier",
        "stdout": "soc.core.notify:StdoutNotifier",
    },
}


def _import_spec(spec):
    mod_name, _, attr = str(spec).partition(":")
    try:
        obj = importlib.import_module(mod_name)
    except ImportError as e:            # e.g. playwright not installed
        raise ProviderError(f"provider module {mod_name!r} cannot be "
                            f"imported: {e}") from e
    try:
        return getattr(obj, attr)
    except AttributeError as e:
        raise ProviderError(f"provider {spec!r} has no {attr!r}") from e


_EP_CACHE = {}


def _entry_points(kind):
    """Third-party providers, read from the entry-point group once per process.

    `entry_points()` scans the metadata of every distribution installed in the
    environment: 70-88 ms per call on this machine. A round resolves readers,
    writers and a notifier several times, and the hot path runs `fb2 step /
    answer / ok / ack` as separate processes, so the uncached version cost
    seconds per round and made the realised gap between two sends mostly the
    cost of the loop rather than the pacer's distribution - which is exactly
    how `gap_audit_cv` fell from 1.2 to 0.27 once the round started doing more
    observation work. The gap distribution lives in shared/pacing/lognormal.py;
    this cache is what lets the queue actually deliver it.

    Cached per process because the set of installed providers cannot change
    while a round runs: a `pip install` of a provider takes effect on the next
    command, which is how a plugin arriving should behave anyway. A metadata
    scan that fails is cached as empty for the same process rather than
    retried hundreds of times.
    """
    if kind in _EP_CACHE:
        return dict(_EP_CACHE[kind])
    out = {}
    try:
        from importlib.metadata import entry_points
        eps = entry_points()
        group = GROUP[kind]
        legacy = LEGACY_GROUPS.get(kind, "")
        for grp in (legacy, group):        # new group last: it wins clashes
            if not grp:
                continue
            found = (eps.select(group=grp) if hasattr(eps, "select")
                     else eps.get(grp, []))
            for ep in found or []:
                out[ep.name] = f"{ep.module}:{ep.attr}" if not getattr(
                    ep, "value", "") else ep.value
    except Exception:
        pass
    _EP_CACHE[kind] = dict(out)
    return dict(out)


def _specs(kind):
    specs = dict(BUILTIN[kind])
    specs.update(_entry_points(kind))     # third parties win on name clashes
    return specs


def names(kind):
    return sorted(_specs(kind))


def build(kind, name, ctx):
    """Instantiate a provider. `ctx` is soc.core.providers.base.Ctx."""
    if not name:
        raise ProviderError(f"no {kind} provider selected")
    specs = _specs(kind)
    if name not in specs:
        raise ProviderError(
            f"unknown {kind} provider {name!r}; known: {', '.join(names(kind))}")
    cls = _import_spec(specs[name])
    try:
        return cls(ctx)
    except ProviderError:
        raise
    except Exception as e:
        raise ProviderError(f"{kind} provider {name!r} failed to start: "
                            f"{type(e).__name__}: {e}") from e


def capabilities(obj, default=()):
    fn = getattr(obj, "capabilities", None)
    if not callable(fn):
        return set(default)
    try:
        return set(fn() or ())
    except Exception:
        return set(default)


def check_capability(kind, obj, what, what_names=None):
    """A binding to a provider that cannot do the job is an error, not a
    fallback (doctor surfaces it)."""
    have = capabilities(obj, default=())
    if what in have:
        return
    raise ProviderError(
        f"{kind} provider {getattr(obj, 'name', '?')!r} cannot do "
        f"{what_names or what!r} (capabilities: "
        f"{', '.join(sorted(have)) or 'none reported'})")


__all__ = ["build", "names", "capabilities", "check_capability", "Ctx",
           "Target", "SendResult", "canonical", "ProviderError",
           "ReadBudgetExhausted", "ReadUnavailable", "SelectorDrift",
           "WriteUnsupported", "Blocked", "NeedsHuman", "Permanent",
           "RetryLater", "PURPOSES_READ", "KINDS_WRITE"]
