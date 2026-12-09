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

import sys
from dataclasses import dataclass, field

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


def emit(cfg, st, notifier=None, now=None, force=False):
    """Hand pending notifications to the notifier, honouring merge+throttle.
    Returns what happened; state-only deliveries stay pending (the agent
    acks them after it delivers on its own channel)."""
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
    if len(rows) >= max(2, merge_after):
        body = " ｜ ".join(f"{i + 1}) {trunc(r['text'], 120)}"
                           for i, r in enumerate(rows[:merge_after * 2]))
        text = f"{len(rows)} things need attention (merged so you are not " \
               f"spammed): {body}"
        ids = [r["id"] for r in rows[:merge_after * 2]]
        _deliver(cfg, st, notifier, text, ids, "merged", out, now,
                 force=force)
        return out
    for r in rows:
        if left <= 0:
            out.append({"ids": [r["id"]], "text": r["text"],
                        "kind": r["kind"], "channel": notifier.channel,
                        "delivered": False, "note": "throttled this minute"})
            continue
        _deliver(cfg, st, notifier, r["text"], [r["id"]], r["kind"], out, now,
                 force=force)
        left -= 1
    return out


def _deliver(cfg, st, notifier, text, ids, kind, out, now, force=False):
    try:
        ref = notifier.send(text)
    except Exception as e:
        out.append({"ids": ids, "text": text, "kind": kind,
                    "channel": getattr(notifier, "channel", "?"),
                    "delivered": False,
                    "note": f"notifier failed: {type(e).__name__}: {e}"})
        return
    delivered = bool(ref) or getattr(notifier, "channel", "") == "stdout"
    _spend(cfg, st, now)
    if delivered:
        st.ack_notifs(ids=ids)
    out.append({"ids": ids, "text": text, "kind": kind,
                "channel": getattr(notifier, "channel", "?"),
                "delivered": delivered, "note": str(ref or "state-only; "
                                                    "agent must deliver "
                                                    "and `@PROG@ ack`")})


def problems(cfg, st, notifier=None):
    """Doctor/risk: is the notify path configured sensibly?"""
    notifier = notifier or build(cfg, st)
    out = list(notifier.check() or [])
    oldest = st.oldest_pending_notif_age_s()
    if oldest > 86400:
        out.append(f"oldest unacknowledged notification is {oldest // 3600}h "
                   f"old — the agent is not delivering/acking (`@PROG@ ack "
                   f"--all`)")
    return out


def _now():
    import time
    return time.time()
