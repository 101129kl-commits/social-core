"""Notifications: the tool produces data, the agent decides how to deliver.

fb-tools v1 pushed LINE itself (with retry/flush verbs and a bind ritual).
In the deployed shape the supervising agent already has a channel it trusts
(Hermes cards, pi chat, Discord, LINE quick-replies), so here:

  * a notification is a row (state) — it is never lost, and an undelivered
    one comes back next round instead of vanishing;
  * `facebook step --json` hands the pending ones to the agent, and the agent
    calls `facebook ack <id...>` (or `--all`) once it has delivered them;
  * notify providers are pluggable anyway (`facebook.notifiers`): "stdout"
    prints the NOTIFY| line for an operator watching the terminal, and a
    third-party adapter (LINE/Discord) can deliver itself and mark acked.

Notification storms are themselves a behavioural tell, so the tool merges
(>= merge_after pending become one message) and throttles (max_per_min).
Nobody — not the agent, not an adapter — should open a second channel and
start pushing on its own.
"""

import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from types import SimpleNamespace

from . import providers
from .util import one_line, trunc


@dataclass
class Sent:
    ids: list = field(default_factory=list)
    text: str = ""
    kind: str = ""
    channel: str = ""
    delivered: bool = False
    note: str = ""


def build(cfg, st):
    name = str(cfg.notify.get("provider") or "json")
    try:
        return providers.build("notify", name, _ctx(cfg, st))
    except providers.ProviderError as e:
        # a missing notifier must never stop the round: stay state-only
        return JsonNotifier(_ctx(cfg, st), note=str(e))


def _ctx(cfg, st):
    name = str(cfg.notify.get("provider") or "json")
    return providers.Ctx(identity=cfg.identity, kind="notify", name=name,
                         opts=cfg.provider_opts(name),
                         secrets=cfg.secrets(name), paths=cfg.paths,
                         limits=cfg.limits, kv=st, tz=cfg.tz)


class JsonNotifier:
    """State-only: the round's JSON is the delivery."""
    channel = "json"

    def __init__(self, ctx=None, note=""):
        self.ctx = ctx
        self.note = note

    def check(self):
        return [self.note] if self.note else []

    def send(self, text):
        return ""


class StdoutNotifier:
    """Prints NOTIFY| <one line>; the operator/agent watching stdout reads
    it, so a printed line counts as delivered (it acks)."""
    channel = "stdout"

    def __init__(self, ctx=None, note=""):
        self.ctx = ctx
        self.note = note

    def check(self):
        return []

    def send(self, text):
        print(f"NOTIFY| {one_line(text)}", flush=True)
        return "stdout"


def _post_json(url, payload, timeout_s=10.0, headers=None):
    """One POST of a JSON body; returns the HTTP status. The seam tests use:
    a notifier that cannot be exercised offline will not be exercised."""
    req = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST")
    with urllib.request.urlopen(req, timeout=float(timeout_s)) as resp:
        return int(resp.status)


class WebhookNotifier:
    """POST each delivered notification to an operator-declared URL.

    This is the delivery the json notifier deliberately does not do: with a
    webhook bound, `emit` acks the row itself once the endpoint answers 2xx,
    so a cron-only deployment (no supervising agent to ack) still drains its
    notifications. A failed POST returns "" — the row stays pending and the
    next round retries it, exactly like an unacked agent delivery.

    Formats: `generic` {text, identity}, `discord` {content} (an incoming
    webhook URL), `telegram` {chat_id, text} (a bot sendMessage URL with the
    token in an env-named path). The URL and any token come from the
    environment by NAME (`url_env`, or a `secret_env` entry): a webhook URL
    is a credential, so it never has to live in config.toml. LINE needs its
    own signature scheme and stays with agent-side adapters.
    """

    channel = "webhook"

    def __init__(self, ctx=None, note=""):
        self.ctx = ctx
        self.note = note
        self.opts = dict(getattr(ctx, "opts", None) or {})
        self.secrets = dict(getattr(ctx, "secrets", None) or {})
        self.identity = str(getattr(ctx, "identity", "") or "")

    def _env(self, opt_name, secret_key=None):
        if secret_key and self.secrets.get(secret_key):
            return self.secrets[secret_key]
        env_name = str(self.opts.get(opt_name) or "")
        return os.environ.get(env_name, "") if env_name else ""

    def url(self):
        return (self.secrets.get("url") or self._env("url_env")
                or str(self.opts.get("url") or ""))

    def format(self):
        return str(self.opts.get("format") or "generic").strip().lower()

    def check(self):
        problems = []
        if self.note:
            problems.append(self.note)
        if not self.url():
            problems.append(
                "webhook notifier has no URL: set [providers.webhook] "
                "url_env (an environment variable NAME) or a secret_env url")
        if self.format() not in ("generic", "discord", "telegram"):
            problems.append(f"webhook format {self.format()!r}: use generic, "
                            "discord or telegram")
        if self.format() == "telegram" and not self._chat_id():
            problems.append("webhook format=telegram needs a chat_id "
                            "([providers.webhook] chat_id or chat_id_env)")
        return problems

    def _chat_id(self):
        return (self.secrets.get("chat_id") or self._env("chat_id_env")
                or str(self.opts.get("chat_id") or ""))

    def payload(self, text):
        body = one_line(text)
        if self.format() == "discord":
            return {"content": body[:2000]}
        if self.format() == "telegram":
            return {"chat_id": self._chat_id(), "text": body[:4096]}
        return {"text": body, "identity": self.identity}

    def send(self, text):
        url = self.url()
        if not url or self.check():
            return ""
        headers = {}
        token = self.secrets.get("token") or self._env("token_env")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            timeout = float(self.opts.get("timeout_s") or 10.0)
        except (TypeError, ValueError):
            timeout = 10.0
        try:
            status = _post_json(url, self.payload(text), timeout, headers)
        except Exception:
            return ""           # stays pending; the next round retries it
        return "webhook" if 200 <= status < 300 else ""


def queue(st, kind, text, event_id=None):
    """-> (id, created). Duplicate pending text is not queued twice."""
    return st.add_notif(kind, one_line(text), event_id)


def pending(st, limit=50):
    return st.notifs("pending", limit=limit)


def pending_payload(st, limit=50):
    return [{"id": n["id"], "kind": n["kind"], "text": n["text"],
             "event_id": n["event_id"], "age_s": int(_now() -
                                                     n["created_at"])}
            for n in pending(st, limit)]


def ack(st, ids=None, all_=False):
    return st.ack_notifs(ids=ids, all_=all_)


def _throttle_left(cfg, st, now):
    window = st.kv_get("notif_window")
    sent = st.kv_int("notif_sent", 0)
    if window != str(int(now // 60)):
        st.kv_set("notif_window", str(int(now // 60)))
        st.kv_set("notif_sent", 0)
        sent = 0
    return max(0, int(cfg.notify.get("max_per_min") or 6) - sent)


def _spend(cfg, st, now, n=1):
    _throttle_left(cfg, st, now)
    st.kv_set("notif_sent", st.kv_int("notif_sent", 0) + n)


_ROUTE_FIELDS = ("format", "url", "url_env", "token_env", "chat_id",
                 "chat_id_env", "timeout_s")


def _routes(cfg, st, default_notifier):
    """[[notify.routes]] -> [(name, kinds, notifier)].

    Each route overrides the webhook provider's opts for the kinds it
    claims (first match wins; an empty kinds list is a catch-all). A route
    that cannot build degrades to a state-only notifier carrying the
    problem in its note (surfaced by `problems()`), never an exception
    into the round: its rows simply stay pending, like agent-delivered
    ones. With no routes configured this returns [] and `emit` behaves
    exactly as the single-notifier version always did.
    """
    defs = (cfg.notify.get("routes") or []) if cfg is not None else []
    out = []
    for i, rd in enumerate(defs):
        if not isinstance(rd, dict):
            continue
        rname = str(rd.get("name") or f"route{i + 1}")
        kinds = {str(k) for k in (rd.get("kinds") or [])}
        pname = str(rd.get("provider") or "webhook")
        try:
            base_opts = dict(cfg.provider_opts(pname) or {})
        except Exception:
            base_opts = {}
        try:
            base_secrets = dict(cfg.secrets(pname) or {})
        except Exception:
            base_secrets = {}
        merged = {**base_opts,
                  **{k: rd[k] for k in _ROUTE_FIELDS if k in rd}}
        rctx = SimpleNamespace(opts=merged, secrets=base_secrets,
                               identity=cfg.identity)
        try:
            nt = providers.build("notify", pname, rctx)
        except Exception as e:
            nt = JsonNotifier(rctx, note=f"route {rname}: {e}")
        out.append((rname, kinds, nt))
    return out


def _route_for(routes, kind, default_notifier):
    for rname, kinds, nt in routes:
        if not kinds or kind in kinds:
            return rname, nt
    return "", default_notifier


def emit(cfg, st, notifier=None, now=None, force=False):
    """Hand pending notifications to the notifier(s), honouring
    merge+throttle. Returns what happened; state-only deliveries stay
    pending (the agent acks them after it delivers on its own channel).

    With `[[notify.routes]]` configured, rows are grouped by delivery
    route first (e.g. action-required kinds to one channel, operational
    chatter to another) and merge/throttle apply WITHIN each group, so an
    urgent item is never folded into an ops digest or vice versa. The
    throttle budget itself stays global across routes.
    """
    import time
    now = now or time.time()
    notifier = notifier or build(cfg, st)
    rows = pending(st, limit=200)
    if not rows:
        return []
    out = []
    merge_after = int(cfg.notify.get("merge_after") or 4)
    left = 10 ** 9 if force else _throttle_left(cfg, st, now)
    if left <= 0:
        return [{"ids": [r["id"] for r in rows], "text": "",
                 "kind": "throttled", "channel": notifier.channel,
                 "delivered": False,
                 "note": f"max_per_min {cfg.notify.get('max_per_min')} "
                         f"reached; {len(rows)} still pending"}]
    routes = _routes(cfg, st, notifier)
    groups = {}
    order = []
    for r in rows:
        rname, nt = _route_for(routes, r["kind"], notifier)
        key = id(nt)
        if key not in groups:
            groups[key] = (rname, nt, [])
            order.append(key)
        groups[key][2].append(r)
    for key in order:
        rname, nt, grows = groups[key]
        if len(grows) >= max(2, merge_after):
            body = " ｜ ".join(f"{i + 1}) {trunc(r['text'], 120)}"
                               for i, r in enumerate(grows[:merge_after * 2]))
            text = f"{len(grows)} things need attention (merged so you are not " \
                   f"spammed): {body}"
            ids = [r["id"] for r in grows[:merge_after * 2]]
            if left > 0:
                _deliver(cfg, st, nt, text, ids, "merged", out, now,
                         force=force, route=rname)
                left -= 1
            else:
                out.append({"ids": ids, "text": text, "kind": "merged",
                            "channel": nt.channel, "route": rname,
                            "delivered": False,
                            "note": "throttled this minute"})
            continue
        for r in grows:
            if left <= 0:
                out.append({"ids": [r["id"]], "text": r["text"],
                            "kind": r["kind"], "channel": nt.channel,
                            "route": rname,
                            "delivered": False, "note": "throttled this minute"})
                continue
            _deliver(cfg, st, nt, r["text"], [r["id"]], r["kind"], out, now,
                     force=force, route=rname)
            left -= 1
    return out


def _deliver(cfg, st, notifier, text, ids, kind, out, now, force=False,
             route=""):
    try:
        ref = notifier.send(text)
    except Exception as e:
        out.append({"ids": ids, "text": text, "kind": kind, "route": route,
                    "channel": getattr(notifier, "channel", "?"),
                    "delivered": False,
                    "note": f"notifier failed: {type(e).__name__}: {e}"})
        return
    delivered = bool(ref) or getattr(notifier, "channel", "") == "stdout"
    _spend(cfg, st, now)
    if delivered:
        st.ack_notifs(ids=ids)
    out.append({"ids": ids, "text": text, "kind": kind, "route": route,
                "channel": getattr(notifier, "channel", "?"),
                "delivered": delivered, "note": str(ref or "state-only; "
                                                    "agent must deliver "
                                                    "and `@PROG@ ack`")})


def problems(cfg, st, notifier=None):
    """Doctor/risk: is the notify path configured sensibly?"""
    notifier = notifier or build(cfg, st)
    out = list(notifier.check() or [])
    for rname, _kinds, nt in _routes(cfg, st, notifier):
        out.extend(f"route {rname}: {p}" for p in (nt.check() or []))
    oldest = st.oldest_pending_notif_age_s()
    if oldest > 86400:
        out.append(f"oldest unacknowledged notification is {oldest // 3600}h "
                   f"old — the agent is not delivering/acking (`@PROG@ ack "
                   f"--all`)")
    return out


def _now():
    import time
    return time.time()
