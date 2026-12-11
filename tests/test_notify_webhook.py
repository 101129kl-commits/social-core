"""Webhook notifier: delivery without a supervising agent to ack.

The json notifier is state-only by design (the agent delivers elsewhere and
acks); a cron-only deployment therefore accumulates pending rows forever.
The webhook notifier POSTs and lets `emit` ack on a 2xx. These checks pin
the contract offline: formats, env-named URL/token, and failure = "" (the
row stays pending and the next round retries it), never an exception into
the round.
"""
from types import SimpleNamespace

import pytest

from soc.core import notify


def _ctx(opts=None, secrets=None, identity="personal-1"):
    return SimpleNamespace(opts=opts or {}, secrets=secrets or {},
                           identity=identity)


def _capture(monkeypatch, status=200):
    seen = {}

    def fake(url, payload, timeout_s=10.0, headers=None):
        seen.update(url=url, payload=payload, timeout=timeout_s,
                    headers=headers or {})
        return status

    monkeypatch.setattr(notify, "_post_json", fake)
    return seen


def test_generic_format_posts_text_and_identity(monkeypatch):
    seen = _capture(monkeypatch)
    n = notify.WebhookNotifier(_ctx({"url": "https://hooks.example/x"}))
    assert n.send("需要你看一下") == "webhook"
    assert seen["payload"] == {"text": "需要你看一下",
                               "identity": "personal-1"}
    assert seen["url"] == "https://hooks.example/x"


def test_discord_and_telegram_shapes(monkeypatch):
    seen = _capture(monkeypatch)
    d = notify.WebhookNotifier(_ctx({"url": "https://discord.example/x",
                                     "format": "discord"}))
    assert d.send("hi") == "webhook"
    assert seen["payload"] == {"content": "hi"}

    t = notify.WebhookNotifier(_ctx({"url": "https://tg.example/send",
                                     "format": "telegram",
                                     "chat_id": "42"}))
    assert t.send("hi") == "webhook"
    assert seen["payload"] == {"chat_id": "42", "text": "hi"}


def test_url_and_token_come_from_env_by_name(monkeypatch):
    monkeypatch.setenv("SOC_TEST_HOOK", "https://secret.example/hook")
    monkeypatch.setenv("SOC_TEST_HOOK_TOKEN", "tok123")
    seen = _capture(monkeypatch)
    n = notify.WebhookNotifier(_ctx({"url_env": "SOC_TEST_HOOK",
                                     "token_env": "SOC_TEST_HOOK_TOKEN"}))
    assert n.send("hi") == "webhook"
    assert seen["url"] == "https://secret.example/hook"
    assert seen["headers"]["Authorization"] == "Bearer tok123"


def test_no_url_is_a_problem_and_nothing_is_sent(monkeypatch):
    seen = _capture(monkeypatch)
    n = notify.WebhookNotifier(_ctx({}))
    assert n.check(), n.check()
    assert n.send("hi") == ""
    assert "url" not in seen


def test_an_endpoint_failure_leaves_the_row_pending(monkeypatch):
    def boom(url, payload, timeout_s=10.0, headers=None):
        raise OSError("connection refused")

    monkeypatch.setattr(notify, "_post_json", boom)
    n = notify.WebhookNotifier(_ctx({"url": "https://hooks.example/x"}))
    # "" is the undelivered answer: emit keeps the row for the next round
    assert n.send("hi") == ""


def test_a_non_2xx_answer_is_not_a_delivery(monkeypatch):
    _capture(monkeypatch, status=500)
    n = notify.WebhookNotifier(_ctx({"url": "https://hooks.example/x"}))
    assert n.send("hi") == ""


def test_the_registry_builds_the_webhook_notifier():
    from soc.core import providers
    n = providers.build("notify", "webhook",
                        _ctx({"url": "https://hooks.example/x"}))
    assert isinstance(n, notify.WebhookNotifier)


def _emit_cfg(routes=None, provider_opts=None):
    notify_cfg = {"provider": "webhook", "max_per_min": 99, "merge_after": 4}
    if routes is not None:
        notify_cfg["routes"] = routes
    return SimpleNamespace(
        notify=notify_cfg, identity="personal-1", paths=None, limits=None,
        tz="Asia/Taipei",
        provider_opts=lambda name: dict(provider_opts or {}),
        secrets=lambda name: {})


def _state(tmp_path):
    from soc.core.state import State

    return State(str(tmp_path / "s.db"), tz="Asia/Taipei", platform="facebook")


def test_routes_deliver_by_kind_and_ack_what_landed(tmp_path, monkeypatch):
    """[[notify.routes]] splits delivery: action-required kinds go to one
    channel, ops chatter to another, unclaimed kinds to the default.
    Delivered rows ack; the kinds never share a merge group."""
    from soc.core.state import State  # noqa: F401  (State used via _state)

    seen = {}

    def fake(url, payload, timeout_s=10.0, headers=None):
        seen.setdefault(url, []).append(payload)
        return 200

    monkeypatch.setattr(notify, "_post_json", fake)
    cfg = _emit_cfg(routes=[
        {"name": "action", "kinds": ["pending", "needs_human"],
         "format": "discord", "url": "https://discord.example/action"},
        {"name": "ops", "kinds": ["digest", "read_budget"],
         "format": "generic", "url": "https://ops.example/hook"},
    ], provider_opts={"url": "https://default.example/x"})
    st = _state(tmp_path)
    notify.queue(st, "pending", "draft held")
    notify.queue(st, "digest", "daily summary")
    notify.queue(st, "approved", "draft approved")
    out = notify.emit(cfg, st, force=True)
    assert {o["route"] for o in out} == {"action", "ops", ""}
    by_url = {u: ps[0] for u, ps in seen.items()}
    assert by_url["https://discord.example/action"] == {"content": "draft held"}
    assert by_url["https://ops.example/hook"]["text"] == "daily summary"
    assert by_url["https://default.example/x"]["text"] == "draft approved"
    assert notify.pending(st) == []
    st.close()


def test_routes_merge_only_within_their_group(tmp_path, monkeypatch):
    seen = {}

    def fake(url, payload, timeout_s=10.0, headers=None):
        seen.setdefault(url, []).append(payload)
        return 200

    monkeypatch.setattr(notify, "_post_json", fake)
    cfg = _emit_cfg(routes=[
        {"name": "action", "kinds": ["pending"],
         "format": "generic", "url": "https://a.example/x"},
        {"name": "ops", "kinds": ["digest"],
         "format": "generic", "url": "https://o.example/x"},
    ])
    st = _state(tmp_path)
    for i in range(5):
        notify.queue(st, "pending", f"held {i}")
    notify.queue(st, "digest", "one digest")
    notify.emit(cfg, st, force=True)
    assert len(seen["https://a.example/x"]) == 1
    assert "5 things need attention" in seen["https://a.example/x"][0]["text"]
    assert seen["https://o.example/x"] == [{"text": "one digest",
                                             "identity": "personal-1"}]
    assert notify.pending(st) == []
    st.close()


def test_a_broken_route_never_blocks_the_others(tmp_path, monkeypatch):
    seen = {}

    def fake(url, payload, timeout_s=10.0, headers=None):
        seen.setdefault(url, []).append(payload)
        return 200

    monkeypatch.setattr(notify, "_post_json", fake)
    cfg = _emit_cfg(routes=[
        {"name": "bad", "kinds": ["pending"], "provider": "nope"},
        {"name": "ops", "kinds": ["digest"],
         "format": "generic", "url": "https://o.example/x"},
    ])
    st = _state(tmp_path)
    notify.queue(st, "pending", "held draft")
    notify.queue(st, "digest", "daily summary")
    out = notify.emit(cfg, st, force=True)
    assert notify.pending(st)[0]["text"] == "held draft"
    assert seen["https://o.example/x"][0]["text"] == "daily summary"
    assert any(o["route"] == "bad" and not o["delivered"] for o in out)
    assert any("route bad" in p for p in notify.problems(cfg, st))
    st.close()
