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
