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

from . import packs
from .providers.base import (Action, Ctx, NeedsHuman, ProviderError, Target,
                             WRITE_PURPOSE, WriteUnsupported)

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
                  "[write] page_post to api if you need it, or leave it "
                  "unbound and fan-page posts are refused politely")
    elif kind == "react":
        advice = ("a reaction needs api (Graph token): bind [write] react to "
                  "api, or leave it unbound and @PROG@ refuses politely")
    else:
        advice = ("bind the purpose to a provider that can do it, or leave it "
                  "unbound so @PROG@ refuses loudly instead of guessing")
    return (f"cannot do {kind}: {provider_name} is bound by [write] {key} "
            f"but has no {kind} action; {advice}")


class Writers:
    def __init__(self, cfg, st, store, no_send=None):
        self.cfg = cfg
        self.st = st
        self.store = store
        self._cache = {}
        self._identity = cfg.identity
        # The platform these actions belong to, resolved once per hub. The pack
        # owns the container vocabulary (`container_key`, `container_prefixes`),
        # and `guard` runs on every enqueue, so this is a dictionary read on the
        # hot path rather than a registry walk. M0.2 ③: this file used to spell
        # Facebook's five prefixes out twice, which meant a second platform's
        # keys were not supported — they were *misread*, silently, as Pages.
        #
        # A selection that cannot be loaded is kept as a finding instead of a
        # traceback, by the same rule `ctx_for` already follows for an unusable
        # provider: the round keeps going, the action goes needs_human, and
        # `doctor`/`config`/`status` say which line is wrong. Sending something
        # to the wrong site is worse than sending nothing, and a crash would
        # also take `status` — the screen you read to find out why — with it.
        wanted = str(getattr(cfg, "platform", "") or "") or packs.active_id()
        try:
            self.pack = packs.resolve(wanted)
            self.pack_problem = ""
        except packs.PackError as e:
            self.pack = None
            self.pack_problem = str(e)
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
            opts = {**opts, "identity_cfg": ident,
                    "account_plan": getattr(self.cfg, "account_plan", {})}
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
        """-> (allowed, key, reason).

        Turning a target into a container key is the pack's job — see
        `soc/core/packs.py` and `soc/platforms/facebook/containers.py` for what
        a wrong answer here looked like (a PTT board became `page/board`, and
        every PTT board collapsed onto one container, which made the scope guard
        unable to say "this board only"). A pack's `container_key` is idempotent
        by load-time law, so a key handed back in returns the same key and no
        special case is needed for it any more.
        """
        if self.pack is None:
            raise NeedsHuman(f"no usable platform pack: {self.pack_problem}")
        key = str(self.pack.container_key(url_or_key) or "")
        table = self.scope_keys()
        if not table:
            return True, key, "scope is empty (guard off)"
        if not key:
            return False, key, "no container could be derived from the target"
        if table.get(key):
            return True, key, "in scope"
        if key in table:
            return False, key, f"container {key} is paused (@PROG@ scope on {key})"
        return False, key, (f"container {key} is not in scope — add it with "
                            f"`@PROG@ scope add <url>` (acting outside your "
                            f"joined/owned containers is the one thing this "
                            f"stack refuses to do)")

    # -------------------------------------------------------------- enqueue
    def enqueue(self, *, kind, text, target, event_id=None, draft_id=None,
                reaction="LIKE", identity=None, approved=False):
        """Queue one action (the queue is the core's single SQLite queue).
        -> action_id. Raises NeedsHuman when the scope guard refuses.

        `approved=True` means a human has already decided on this send — the
        caller passes it from the approve path, never infers it here. It rides in
        the action's own JSON `payload` rather than in a column, because the
        `actions` table has no approval column and this project does not do schema
        migrations (docs/PLAN-v3.md): the two enqueue sites in `flow.py` are the
        whole origin of that fact, one reached only after the gate passed on its own
        (nobody looked at the text), one reached only by `ok` (a person did), and
        the machine-level soft cap treats them differently — an unapproved send
        stops when the shared day total is spent, an approved one keeps going under
        each platform's own hard cap. See `ledger.soft_state`.
        """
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
                   "identity": identity or self._identity,
                   "approved": bool(approved)}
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
            # Neutral wording, on purpose. The old sentence said "in the DOM"
            # and told the reader to "look at the profile", which was Facebook's
            # platform speaking: on a PTT send it would have sent a human to a
            # Facebook profile instead of the article. The core states the rule
            # (no blind retry, because the send may already have landed); where
            # to look is the provider's own sentence, carried in `note` — the
            # same division as the byte budget and the container grammar.
            raise NeedsHuman(
                "sent but the provider could not verify it — check the "
                "provider's own note below before retrying (a blind retry can "
                f"double-post): {note}")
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
            problems, warnings = [], []
            for k in missing:
                note = _capability_note(k, name)
                purpose = WRITE_PURPOSE.get(k, k)
                explicit = k in (getattr(self.cfg, "write", None) or {})
                served = sorted(
                    x for x in kind_list
                    if WRITE_PURPOSE.get(x, x) == purpose and x in have)
                if served and not explicit:
                    # Partial purpose coverage is the shipped example
                    # config's own shape ([write] post = browser serves
                    # group_post; page_post is refused if a draft asks).
                    # That is an intentional partial binding, not a
                    # misbinding: warn with the remedy and what still
                    # works, but do not paint the provider red — and do
                    # not feed the risk officer the same finding every
                    # round for a configuration nobody needs to change.
                    # An explicit kind binding the provider cannot serve
                    # stays a hard problem below: the operator asked for
                    # exactly that action, by name.
                    warnings.append(
                        note + f" (partial: [write] {purpose} still "
                               f"serves {', '.join(served)}; this kind "
                               f"is refused if a draft asks for it)")
                else:
                    problems.append(note)
            extra = {}
            if hasattr(obj, "health"):
                try:
                    extra = dict(obj.health(online=online) or {})
                except Exception as e:
                    problems.append(f"health check failed: {e}")
            extra.setdefault("provider", name)
            extra["kinds"] = kind_list
            extra["problems"] = problems + list(extra.get("problems") or [])
            extra["warnings"] = warnings + list(extra.get("warnings") or [])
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
