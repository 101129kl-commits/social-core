"""The read side: purpose -> provider, plus the core-side read budget.

fb-tools hard-coded `if route.route == "api": ... else: ...` into every
fetch. Here the core asks for a *purpose* (feed / comments / replies /
profile) and the config decides which provider serves it, per purpose:

    [read]
    feed = "browser"; comments = "browser"; replies = "browser"
    profile = "api"                # lookups that Graph answers fine

Three rules this module exists to enforce:

1. **Reads are metered by the core.** A provider's request volume is
   itself a detection signal, so the daily cap lives here (state Budget)
   and a provider may only *agree* by raising ReadBudgetExhausted.
2. **A read failure never breaks the round.** ReadUnavailable /
   SelectorDrift / ProviderError come back as an error string the scout
   records; the round continues with the other containers.
3. **No silent substitution.** If the bound provider cannot do a purpose,
   that is a loud error surfaced by `facebook doctor` / `status`, never a
   quiet fallback to whichever provider happens to be installed.
"""

import time
from dataclasses import dataclass, field

from . import providers
from .providers.base import (Ctx, ProviderError, ReadBudgetExhausted,
                             ReadUnavailable, SelectorDrift, Target)
from .shared.pacing.budget import Budget
from .shared.pacing.lognormal import LogNormalInterval
from .util import day_str

#: Hard cap on one pace sleep, whatever the configured median says. Without
#: it a deployment whose [read_budget] median_gap_s is 900 s spends every
#: round asleep between reads (measured live 2026-12-11: a group patrol sat
#: in _pace for most of 8.5 minutes while the fetch itself took 14 s). The
#: cap bounds a round's worst case; spacing closer than the cap is still
#: governed by the configured median.
PACE_SLEEP_CAP_S = 180.0


@dataclass
class ReadResult:
    rows: list = field(default_factory=list)
    cursor: str = ""
    error: str = ""
    provider: str = ""
    stopped: bool = False          # budget spent / stopped for the day
    # why it failed, in the exit-code language the round speaks:
    # "budget" (exit 5: stop reading today), "drift" (needs x-probe),
    # "unavailable", "config" (a binding problem: doctor material)
    kind: str = ""

    @property
    def ok(self):
        return not self.error


class Readers:
    def __init__(self, cfg, st, sleep_fn=time.sleep):
        self.cfg = cfg
        self.st = st
        self._sleep = sleep_fn
        self._cache = {}
        self._readers = {}
        self._health = {}
        self._identity = cfg.identity
        self._budget = Budget(str(st.path), self._identity,
                              daily_cap=int(cfg.read_limits["daily_cap"]),
                              hourly_soft_cap=None,
                              day_fn=lambda ts: day_str(ts, cfg.tz))
        self._interval = None
        med = float(cfg.read_limits.get("median_gap_s") or 0)
        if med > 0:
            self._interval = LogNormalInterval(
                med, sigma=float(cfg.read_limits.get("gap_sigma") or 0.7),
                floor_s=float(cfg.read_limits.get("floor_s") or 45.0))

    # ------------------------------------------------------------- wiring
    def ctx_for(self, name, kind="read"):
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

    def provider(self, name, purpose=""):
        if name in self._cache:
            obj = self._cache[name]
            if purpose:
                self._check_caps(name, obj, purpose)
            return obj
        try:
            obj = providers.build("read", name, self.ctx_for(name, "read"))
        except ProviderError as e:
            self._health[name] = {"provider": name, "ok": False,
                                  "problems": [str(e)], "unreachable": True}
            raise
        self._cache[name] = obj
        self._readers[name] = obj
        if purpose:
            self._check_caps(name, obj, purpose)
        return obj

    @staticmethod
    def _check_caps(name, obj, purpose):
        have = providers.capabilities(obj, default=())
        if have and purpose not in have:
            raise providers.ProviderError(
                f"read provider {name!r} cannot do read.{purpose} "
                f"(capabilities: {', '.join(sorted(have)) or 'none'})")

    def bound_providers(self):
        """purpose -> provider name, as configured."""
        return {p: self.cfg.read_provider(p) for p in
                providers.base.PURPOSES_READ}

    # -------------------------------------------------------------- budget
    def budget_left(self, now=None):
        return int(self._budget.remaining_today(now))

    def _budget_take(self, now=None):
        if self.budget_left(now) <= 0:
            return False
        return bool(self._budget.try_consume(now or time.time(), "read"))

    def stop_reason(self):
        return self.st.kv_get("read_stop_reason")

    def _stop(self, why):
        self.st.kv_set("read_stop_reason", why)
        self.st.kv_set("read_stop_day", self.st.today_str())

    def _reset_stop_if_new_day(self):
        if self.st.kv_get("read_stop_day") != self.st.today_str():
            self.st.kv_del("read_stop_reason")
            self.st.kv_del("read_stop_day")

    def _pace(self):
        """Reads need their own tempo too (a browser that scrapes 500
        posts in five minutes looks nothing like a person browsing)."""
        if not self._interval:
            return
        now = time.time()
        next_at = self.st.kv_float("read_next_at", 0.0)
        if now < next_at:
            self._sleep(max(0.5, min(next_at - now, PACE_SLEEP_CAP_S)))
        self.st.kv_set("read_next_at",
                       time.time() + self._interval.sample())

    # ---------------------------------------------------------------- read
    def read(self, purpose, target, limit=25, cursor=None, force=False):
        """One fetch. Never raises: failures arrive as ReadResult.error."""
        self._reset_stop_if_new_day()
        name = self.cfg.read_provider(purpose)
        if not name:
            return ReadResult(error=f"read.{purpose} is not bound to a "
                                    f"provider", provider="",
                              kind="config")
        if self.stop_reason() and not force:
            why = self.stop_reason()
            return ReadResult(error=why, stopped=True, provider=name,
                              kind="budget" if "budget" in why else
                              "unavailable")
        if not force and not self._budget_take():
            why = (f"read budget exhausted today "
                   f"({self.cfg.read_limits['daily_cap']} fetches) — stop "
                   f"patrolling, resume tomorrow")
            self._stop(why)
            return ReadResult(error=why, stopped=True, provider=name,
                              kind="budget")
        try:
            obj = self.provider(name, purpose)
        except providers.ProviderError as e:
            self._health[name] = {"provider": name, "ok": False,
                                  "problems": [str(e)], "unreachable": True}
            return ReadResult(error=str(e), provider=name, kind="config")
        if not force:
            self._pace()
        target = target if isinstance(target, Target) else Target()
        try:
            if purpose == "feed":
                rows, cursor2 = obj.read_feed(target, limit=limit,
                                              cursor=cursor)
            elif purpose == "comments":
                rows, cursor2 = obj.read_comments(target, limit=limit), ""
            elif purpose == "replies":
                rows, cursor2 = obj.read_replies(limit=limit), ""
            elif purpose == "profile":
                rows, cursor2 = obj.read_profile(target), ""
            else:
                return ReadResult(error=f"unknown read purpose {purpose!r}",
                                  provider=name, kind="config")
        except ReadBudgetExhausted as e:
            self._stop(f"read budget exhausted: {e}")
            return ReadResult(error=str(e), provider=name, stopped=True,
                              kind="budget")
        except (ReadUnavailable, SelectorDrift, ProviderError) as e:
            self._health[name] = {"provider": name, "ok": False,
                                  "problems": [str(e)],
                                  "drift": isinstance(e, SelectorDrift)}
            return ReadResult(error=str(e), provider=name,
                              kind="drift" if isinstance(e, SelectorDrift)
                              else "unavailable")
        except Exception as e:
            return ReadResult(error=f"{type(e).__name__}: {e}",
                              provider=name, kind="unavailable")
        self._health[name] = {"provider": name, "ok": True, "problems": []}
        return ReadResult(rows=list(rows or []), cursor=cursor2 or "",
                          provider=name)

    # -------------------------------------------------------------- health
    def health(self, online=False):
        """Per-provider health for `status`/`doctor`: unreachable is a
        finding, never a crash (the other providers keep reporting)."""
        by_name = {}
        for purpose, name in self.bound_providers().items():
            if not name:
                by_name.setdefault("(unbound)", []).append(f"{purpose}:none")
                continue
            by_name.setdefault(name, []).append(purpose)
        out = {}
        for name, purposes in by_name.items():
            if name == "(unbound)":
                out["(unbound)"] = {"ok": False,
                                    "problems": ["read purposes with no "
                                                "provider: "
                                                + ",".join(purposes)],
                                    "purposes": purposes}
                continue
            problems = []
            for purpose in purposes:
                try:
                    self.provider(name, purpose)
                except providers.ProviderError as e:
                    problems.append(f"[read].{purpose}: {e}")
            if problems:
                out[name] = {"provider": name, "ok": False,
                             "problems": problems, "purposes": purposes}
                continue
            obj = self._cache[name]
            if hasattr(obj, "health"):
                try:
                    h = dict(obj.health(online=online) or {})
                except Exception as e:
                    h = {"ok": False, "problems": [f"health check failed: "
                                                   f"{e}"]}
            else:
                h = {"ok": not self._health.get(name, {}).get("problems"),
                     "problems": list(
                         self._health.get(name, {}).get("problems") or [])}
            h.setdefault("provider", name)
            h["purposes"] = purposes
            h["problems"] = problems + list(h.get("problems") or [])
            h["ok"] = h["ok"] and not problems
            out[name] = h
        return out

    def close(self):
        for obj in self._cache.values():
            try:
                close = getattr(obj, "close", None)
                if callable(close):
                    close()
            except Exception:
                pass
        self._cache.clear()
