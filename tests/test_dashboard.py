"""The dashboard is a renderer plus the real verbs - never a second state.

D2 (`docs/DEFERRED-NEXT-ROUND.md`) set the rule before the feature existed:
no loop of its own, no second scheduler, no second store. These checks pin
the three ways a web page could break it: growing its own vocabulary of
actions, running them somewhere other than the deployment the shared ledger
names, or letting a page it did not serve drive them.
"""
from __future__ import annotations

import http.client
import json
import threading
import urllib.error
import urllib.request

import pytest

from soc.core import dashboard
from soc.core.config import load as load_config


@pytest.fixture(autouse=True)
def shared_ledger_per_test(tmp_path, monkeypatch):
    monkeypatch.setenv("SOC_LEDGER", str(tmp_path / "one" / "ledger.db"))
    yield


def cfg_of(f):
    return load_config(str(f.config), state=str(f.state))


# ------------------------------------------------- the action table is the API

def test_only_the_listed_verbs_and_fields_can_run():
    assert dashboard.action_argv("pause", {"reason": "hi"}) == [
        "pause", "--reason", "hi"]
    assert dashboard.action_argv("ok", {"draft": 7, "force": True}) == [
        "ok", "7", "--force"]
    assert dashboard.action_argv("ack", {"all": True}) == ["ack", "--all"]
    assert dashboard.action_argv("status", {}) == ["status"]
    assert dashboard.action_argv("briefing show", {}) == ["briefing", "show"]


@pytest.mark.parametrize("verb, fields", [
    ("scope", {}),                       # a verb not in the table
    ("briefing delete", {}),             # a subcommand not in the table
    ("pause", {"cmd": "rm"}),             # a field not listed for that verb
    ("briefing show", {"cmd": "rm"}),     # ... even on a subcommand verb
    ("ok", {"draft": "7; rm -rf /"}),     # a value of the wrong type
    ("ok", {"draft": True}),              # bool is not an int here
    ("no", {"draft": 1}),                 # no needs its reason
    ("pause", {"reason": "x" * 501}),     # a field is bounded
])
def test_the_table_refuses_what_it_does_not_serve(verb, fields):
    with pytest.raises(dashboard.BadRequest):
        dashboard.action_argv(verb, fields)


# ------------------------------------------------ one row, one deployment

def test_a_deployment_is_addressed_by_its_ledger_key(fb):
    fb("status")                          # registers this deployment
    cfg = cfg_of(fb)
    entry = dashboard.deployments(cfg)["deployments"][0]
    assert entry["deployment"]
    assert entry["db_path"].endswith("facebook.db")
    assert dashboard.find_deployment(cfg, entry["deployment"]) == entry
    with pytest.raises(dashboard.BadRequest):
        dashboard.find_deployment(cfg, "not-a-registered-deployment")


# ------------------------------------------------------------ the page itself

def test_the_page_carries_the_token_and_no_external_asset():
    html = dashboard.page_html("tok-123")
    assert "tok-123" in html
    assert "http://" not in html and "https://" not in html, \
        "the page must work offline: no CDN, no external fonts"
    assert "dash-lang" in html, "the language choice has to be remembered"
    assert "只顯示可讀的" in html and "readable only" in html, \
        "both languages ship inside the page"


# --------------------------------------------------------------- the server

@pytest.fixture
def server(fb):
    fb("status")
    httpd, token = dashboard.make_server(cfg_of(fb), port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd.server_address[1], token
    httpd.shutdown()
    httpd.server_close()


def _get(port, path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}",
                                timeout=30) as r:
        return r.status, r.read()


def _post(port, payload, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Dashboard-Token"] = token
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/action", method="POST",
        data=json.dumps(payload).encode("utf-8"), headers=headers)
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.status, json.loads(r.read())


def test_the_server_serves_the_page_and_the_deployment_table(server):
    port, _ = server
    status, body = _get(port, "/")
    assert status == 200 and "social-core dashboard" in body.decode("utf-8")
    status, body = _get(port, "/api/deployments")
    table = json.loads(body)
    assert table["deployments"] and table["deployments"][0]["deployment"]


def test_a_write_without_the_token_is_refused(server):
    port, _ = server
    with pytest.raises(urllib.error.HTTPError) as e:
        _post(port, {"deployment": "x", "verb": "status", "fields": {}})
    assert e.value.code == 403


def test_a_foreign_host_header_is_refused(server):
    """A DNS-rebinding page would arrive with its own Host; the token is
    readable from `/` only if we answer that Host at all."""
    port, _ = server
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest("GET", "/", skip_host=True)
    conn.putheader("Host", "evil.example")
    conn.endheaders()
    resp = conn.getresponse()
    assert resp.status == 403
    conn.close()


def test_the_detail_endpoint_renders_the_deployments_own_status(server, fb):
    """The page shows what `status --json` says, not a second reading of the DB."""
    from urllib.parse import quote
    port, _ = server
    entry = dashboard.deployments(cfg_of(fb))["deployments"][0]
    status, body = _get(port, "/api/detail?deployment=" + quote(entry["deployment"]))
    assert status == 200
    d = json.loads(body)
    assert d["briefing"].keys() >= {"enabled", "fresh_items", "sources",
                                    "next_due_s", "last_error"}
    assert set(d["scope"]) == {"containers", "classified"}
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(port, "/api/detail?deployment=not-registered")
    assert e.value.code == 400


def test_a_button_runs_the_real_cli(server, fb):
    """The action path is the same CLI a terminal would run: its exit code and
    its one JSON document come back through the page untouched.

    The rc is compared with the same verb in this process rather than with 0:
    a fresh deployment is allowed to answer "not ready", and the dashboard's
    promise is that it reports that answer, not that it improves it.
    """
    port, token = server
    entry = dashboard.deployments(cfg_of(fb))["deployments"][0]
    status, answer = _post(port, {"deployment": entry["deployment"],
                                 "verb": "status", "fields": {}}, token=token)
    assert status == 200
    assert answer["rc"] == fb("status", json=True).rc, answer
    assert answer["argv"] == ["status"]
    assert json.loads(answer["stdout"])       # one --json document


def test_a_non_loopback_host_needs_to_be_said_out_loud():
    with pytest.raises(ValueError):
        dashboard.serve(None, host="0.0.0.0")
