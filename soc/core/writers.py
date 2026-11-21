"""The write side: purpose/kind -> provider, plus the scope guard.

Two things that used to be scattered across two CLIs now live once, here:

* **The scope guard.** fb-tools kept two lists that had to be pushed into
  each other (`fbarmy scope add` called `fbbrowser allow add`, and a
  failure was only a warning). One table (containers) is the truth: an
  action is refused at enqueue time *and* re-checked immediately before
  the provider touches anything. Outside scope => needs_human (rc=2), the
  action never enters the queue, nothing is dropped.
* **The kind -> provider binding.** [write] binds per purpose
  (comment/reply/post/react), so "read from the API, post from the
  browser" is one line of config, and a writer that cannot do an action
  kind says so (WriteUnsupported) instead of faking success.

Sends here never sleep: the pacer owns the tempo.
"""

from .containers import container_key
from .providers.base import (Action, Ctx, NeedsHuman, ProviderError, Target,
                             WriteUnsupported)

from . import providers


def _capability_note(kind, provider_name):
    """Why a bound action kind cannot be served, in terms of the config key
    the operator can actually edit.

    `[write]` is keyed by *purpose* (comment/reply/post/react) but a provider
    gets asked for an action *kind* (group_comment/page_post/...), so this
    has to translate back: telling someone a "page_post binding" exists sends
    them hunting for a config key that was never there.
    """
    from .providers.base import WRITE_PURPOSE
    key = WRITE_PURPOSE.get(kind, kind)
    if kind == "page_post":
        advice = ("a fan-page post needs api (Graph, Page token): bind "
                  "[write] post to api, or keep that page out of scope")
    elif kind == "react":
        advice = ("a reaction needs api (Graph token): bind [write] react to "
                  "api, or leave it unbound and fb2 refuses politely")
    else:
        advice = ("bind the purpose to a provider that can do it, or leave it "
                  "unbound so fb2 refuses loudly instead of guessing")
    return (f"cannot do {kind}: {provider_name} is bound by [write] {key} "
            f"but has no {kind} action; {advice}")


class Writers:
    def __init__(self, cfg, st, store, no_send=None):
        self.cfg = cfg
        self.st = st
        self.store = store
        self._cache = {}
        self._identity = cfg.identity
        # --no-send / [write] no_send = true: the whole pipeline runs (reads,
        # orders, gate, queue, pacing) but the last click never happens. That
        # is how a first week of trust is earned without touching the account.
        if no_send is None:
            # cfg.no_send is parsed once, as a real bool, in config.load: the
            # raw table used to hand back the string "False", which is
            # truthy, so the documented first-week switch could never be
            # switched off again
            no_send = bool(getattr(cfg, "no_send", False))
        self.no_send = bool(no_send)

    # ------------------------------------------------------------- wiring
    def ctx_for(self, name, kind="write"):
        opts = self.cfg.provider_opts(name)
        ident = self.cfg.identity_cfg(self._identity)
        # only the browser provider gets the identity blob (a profile dir,
        # a locale): every provider validates its own options, so core
        # plumbing must not be sprayed into opts of providers that never
        # asked for it -- a strict provider would call it an unknown key
        if name == "browser":
            opts = {**opts, "identity_cfg": ident}
        return Ctx(identity=self._identity, kind=kind, name=name, opts=opts,
                   secrets=self.cfg.secrets(name), paths=self.cfg.paths,
                   limits=self.cfg.limits, kv=self.st, tz=self.cfg.tz)

    def provider(self, name, kind="", purpose=""):
        obj = self._cache.get(name)
        if obj is None:
            obj = providers.build("write", name, self.ctx_for(name, "write"))
            self._cache[name] = obj
        what = kind or purpose
        if what:
            have = providers.capabilities(obj, default=())
            if have and what not in have:
                raise WriteUnsupported(
                    f"write provider {name!r} cannot do {what!r} "
                    f"(capabilities: {', '.join(sorted(have))})")
        return obj

    def provider_for_kind(self, kind):
        from .providers.base import WRITE_PURPOSE
        name = self.cfg.write_provider(kind)
        if not name:
            raise ProviderError(f"[write] has no provider for {kind!r} "
                                f"(set [write] {WRITE_PURPOSE.get(kind, kind)}"
                                f" = ...)")
        purpose = WRITE_PURPOSE.get(kind, kind)
        try:
            obj = self.provider(name, kind=kind)
        except ProviderError as e:
            # a configured-but-unusable writer (no token, no profile) is a
            # finding: the action goes needs_human, the round keeps going
            raise NeedsHuman(f"write provider {name!r} unusable: {e}") from e
        return name, obj, purpose

    # ---------------------------------------------------------------- guard
    def scope_keys(self):
        """Enabled container keys; empty table = guard off (documented,
        and the only way a bare install can act anywhere)."""
        rows = self.st.containers(enabled_only=False)
        return {r["key"]: bool(r["enabled"]) for r in rows}

    def guard(self, url_or_key):
        """-> (allowed, key, reason)."""
        key = url_or_key if str(url_or_key or "").startswith(
            ("groups/", "page/", "profile/", "pages/", "other/")) else \
            container_key(url_or_key)
        table = self.scope_keys()
        if not table:
            return True, key, "scope is empty (guard off)"
        if not key:
            return False, key, "no container could be derived from the target"
        if table.get(key):
            return True, key, "in scope"
        if key in table:
            return False, key, f"container {key} is paused (fb2 scope on {key})"
        return False, key, (f"container {key} is not in scope — add it with "
                            f"`fb2 scope add <url>` (acting outside your "
                            f"joined/owned containers is the one thing this "
                            f"stack refuses to do)")

    # -------------------------------------------------------------- enqueue
    def enqueue(self, *, kind, text, target, event_id=None, draft_id=None,
                reaction="LIKE", identity=None):
        """Queue one action (the queue is the core's single SQLite queue).
        -> action_id. Raises NeedsHuman when the scope guard refuses."""
        t = target if isinstance(target, Target) else Target(
            url=str((target or {}).get("url") or ""),
            external_id=str((target or {}).get("external_id") or ""),
            container=str((target or {}).get("container") or ""),
            marker=str((target or {}).get("marker") or ""),
            name=str((target or {}).get("name") or ""))
        allowed, key, why = self.guard(t.container or t.url)
        if not allowed:
            raise NeedsHuman(why)
        name, _obj, purpose = self.provider_for_kind(kind)
        payload = {"kind": kind, "text": text, "url": t.url,
                   "external_id": t.external_id, "container": key,
                   "marker": t.marker, "reaction": reaction,
                   "event_id": event_id, "draft_id": draft_id,
                   "writer": name, "purpose": purpose,
                   "identity": identity or self._identity}
        return self.store.enqueue(identity or self._identity, kind, payload)

    # ------------------------------------------------------------- executor
    def executor(self, action):
        """Called by the pacer's Runner for one due action."""
        p = action.payload or {}
        kind = p.get("kind") or action.kind
        t = Target(url=p.get("url", ""), external_id=p.get("external_id", ""),
                   container=p.get("container", ""), marker=p.get("marker",
                                                                  ""),
                   name=p.get("author", ""))
        allowed, key, why = self.guard(t.container or t.url)
        if not allowed:
            raise NeedsHuman(f"left scope before sending: {why}")
        name, obj, _purpose = self.provider_for_kind(kind)
        if self.no_send:
            return f"no-send(dry run):{name}:{kind}"
        a = Action(id=action.id, kind=kind, text=p.get("text", ""), target=t,
                   identity=action.identity,
                   reaction=p.get("reaction") or "LIKE")
        res = obj.send(a)
        status = getattr(res, "status", "ok") or "ok"
        note = getattr(res, "note", "") or ""
        if status == "unverified":
            raise NeedsHuman(
                "sent but not verifiable in the DOM — look at the profile "
                "before retrying (a blind retry can double-post): "
                f"{note}")
        return f"{name}:{getattr(res, 'ref', '') or status}{'; ' + note if note else ''}"

    # --------------------------------------------------------------- health
    def health(self, online=False):
        by_name = {}
        for kind in providers.base.KINDS_WRITE:
            name = self.cfg.write_provider(kind)
            if name:
                by_name.setdefault(name, []).append(kind)
        out = {}
        for name, kind_list in by_name.items():
            try:
                obj = self.provider(name)
            except Exception as e:
                out[name] = {"provider": name, "ok": False,
                             "problems": [f"{name}: {e}"], "kinds": kind_list}
                continue
            have = providers.capabilities(obj, default=())
            missing = [k for k in kind_list if have and k not in have]
            problems = [_capability_note(k, name) for k in missing]
            extra = {}
            if hasattr(obj, "health"):
                try:
                    extra = dict(obj.health(online=online) or {})
                except Exception as e:
                    problems.append(f"health check failed: {e}")
            extra.setdefault("provider", name)
            extra["kinds"] = kind_list
            extra["problems"] = problems + list(extra.get("problems") or [])
            extra["ok"] = bool(extra.get("ok", True)) and not problems
            out[name] = extra
        return out

    def close(self):
        for obj in self._cache.values():
            try:
                fn = getattr(obj, "close", None)
                if callable(fn):
                    fn()
            except Exception:
                pass
        self._cache.clear()
