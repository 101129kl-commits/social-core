"""Facebook Graph API writer (facebook/write/api.py): the ported fb-tools
client had no offline coverage in this tree — every send kind, the error
ladder (613 blocked / 506 rewrite / 190 token / transport retry), the
group_post refusal, and the token-less construction failure, all through
a fake transport."""
import pytest

from soc.core.providers.base import (Action, Blocked, Ctx, NeedsHuman,
                                     Permanent, ProviderError, RetryLater,
                                     Target, WriteUnsupported)
from soc.platforms.facebook.write.api import ApiWriter


class FakeResp:
    def __init__(self, body, status=200, headers=None):
        self._body = body
        self.status_code = status
        self.headers = headers or {}
        self.text = str(body)[:200]

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, resp=None, exc=None):
        self.resp = resp or FakeResp({"id": "999_1"})
        self.exc = exc
        self.calls = []

    def request(self, method, url, params=None, timeout=None):
        self.calls.append((method, url, dict(params or {})))
        if self.exc is not None:
            raise self.exc
        return self.resp


def _writer(session=None, opts=None, monkeypatch=None):
    ctx = Ctx(identity="personal-1", kind="write", name="api",
              opts=opts or {}, secrets={"token": "test-token"})
    w = ApiWriter(ctx)
    if session is not None:
        w.api._s = session
    return w


def _action(kind, external_id="", url="", text="你好"):
    return Action(id=1, kind=kind, text=text,
                  target=Target(url=url, external_id=external_id))


def test_page_post_goes_to_the_feed_endpoint():
    s = FakeSession(FakeResp({"id": "123_456"}))
    w = _writer(s)
    res = w.send(_action("page_post", external_id="1234567890"))
    assert res.status == "ok" and res.ref == "123_456"
    method, url, params = s.calls[0]
    assert method == "POST"
    assert url == "https://graph.facebook.com/v23.0/1234567890/feed"
    assert params["message"] == "你好"
    assert params["access_token"] == "test-token"


def test_comment_and_reply_and_react_endpoints():
    s = FakeSession()
    w = _writer(s)
    w.send(_action("page_comment", external_id="111"))
    w.send(_action("group_comment", external_id="222"))
    w.send(_action("reply_comment", external_id="333"))
    w.send(_action("react", external_id="444"))
    urls = [c[1] for c in s.calls]
    assert urls[0].endswith("/111/comments")
    assert urls[1].endswith("/222/comments")
    assert urls[2].endswith("/333/comments")
    assert urls[3].endswith("/444/reactions")
    assert s.calls[3][2]["type"] == "LIKE"


def test_group_post_is_browser_only():
    w = _writer(FakeSession())
    with pytest.raises(WriteUnsupported):
        w.send(_action("group_post", external_id="555"))


def test_missing_node_is_needs_human_not_a_guess():
    w = _writer(FakeSession())
    with pytest.raises(NeedsHuman):
        w.send(_action("page_comment", url="https://www.facebook.com/"))


def test_rate_limit_blocks_and_cools_down():
    err = {"error": {"code": 613, "message": "too many calls"}}
    w = _writer(FakeSession(FakeResp(err, status=403)))
    with pytest.raises(Blocked):
        w.send(_action("page_comment", external_id="111"))


def test_duplicate_506_asks_for_a_rewrite():
    err = {"error": {"code": 506, "message": "duplicate"}}
    w = _writer(FakeSession(FakeResp(err, status=400)))
    with pytest.raises(NeedsHuman) as ei:
        w.send(_action("page_comment", external_id="111"))
    assert "rewrite" in str(ei.value)


def test_bad_token_190_is_needs_human():
    err = {"error": {"code": 190, "message": "bad token"}}
    w = _writer(FakeSession(FakeResp(err, status=401)))
    with pytest.raises(NeedsHuman):
        w.send(_action("page_post", external_id="123"))


def test_bad_request_is_permanent():
    err = {"error": {"code": 100, "message": "bad object"}}
    w = _writer(FakeSession(FakeResp(err, status=400)))
    with pytest.raises(Permanent):
        w.send(_action("page_comment", external_id="111"))


def test_transport_failure_retries_later():
    w = _writer(FakeSession(exc=ConnectionError("boom")))
    with pytest.raises(RetryLater) as ei:
        w.send(_action("page_comment", external_id="111"))
    assert ei.value.delay_s == 300


def test_dry_run_never_touches_the_network():
    s = FakeSession(exc=AssertionError("network called"))
    w = _writer(s, opts={"dry_run": True})
    res = w.send(_action("page_post", external_id="123"))
    assert res.status == "ok" and res.ref == "dry-run"
    assert s.calls == []


def test_no_token_refuses_to_build(monkeypatch):
    monkeypatch.delenv("FB_GRAPH_TOKEN", raising=False)
    monkeypatch.delenv("FB_PAGE_TOKEN", raising=False)
    ctx = Ctx(identity="personal-1", kind="write", name="api",
              opts={}, secrets={})
    with pytest.raises(ProviderError):
        ApiWriter(ctx)
