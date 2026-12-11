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


def test_the_dashboard_token_survives_a_restart(fb):
    """A per-process token orphaned every open tab at each restart (its
    auto-loaded tasks POSTs failed token checks forever). The token is
    persisted beside the shared ledger and reused."""
    httpd1, t1 = dashboard.make_server(cfg_of(fb), port=0)
    httpd1.server_close()
    httpd2, t2 = dashboard.make_server(cfg_of(fb), port=0)
    httpd2.server_close()
    assert t1 == t2 and len(t1) >= 32


def test_draft_history_is_newest_first_and_skips_pending(tmp_path):
    """The permanent handled-drafts record: newest first, pending drafts
    excluded (they live in their own live section), action status carried
    through so the page can label sent/queued/rejected."""
    import sqlite3

    db = tmp_path / "s.db"
    con = sqlite3.connect(str(db))
    con.executescript("""
      CREATE TABLE containers(id INTEGER PRIMARY KEY, key TEXT);
      CREATE TABLE events(id INTEGER PRIMARY KEY, author TEXT,
                          container_id INTEGER);
      CREATE TABLE actions(id INTEGER PRIMARY KEY, status TEXT);
      CREATE TABLE drafts(id INTEGER PRIMARY KEY, event_id INTEGER,
                          text TEXT, status TEXT, action_id INTEGER,
                          created_at REAL, updated_at REAL);
      INSERT INTO containers VALUES (3, 'groups/978383955135083');
      INSERT INTO events VALUES (6, '林佳澄', 3);
      INSERT INTO actions VALUES (1, 'done'), (2, 'queued');
      INSERT INTO drafts VALUES (1, 6, '已送出草稿', 'queued', 1, 100.0, 300.0);
      INSERT INTO drafts VALUES (2, 6, '還在等你', 'pending', NULL, 100.0, 400.0);
      INSERT INTO drafts VALUES (3, 6, '被退回草稿', 'rejected', NULL, 100.0, 200.0);
      INSERT INTO drafts VALUES (4, 6, '排隊中草稿', 'queued', 2, 100.0, 500.0);
    """)
    con.commit()
    con.close()
    hist = dashboard._draft_history(str(db))
    assert [h["id"] for h in hist] == [4, 1, 3]
    assert hist[0]["action_status"] == "queued"
    assert hist[1]["action_status"] == "done"
    assert hist[1]["author"] == "林佳澄"
    assert hist[1]["container"] == "groups/978383955135083"
    assert hist[1]["ts"] == 300.0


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


# --------------------------------------------- v2: voices, lists, pipeline

def test_unwrap_reads_every_voice():
    domain = {"pacer": {"paused": False}, "briefing": {}, "counts": {}}
    assert dashboard.unwrap_payload(domain) == domain
    assert dashboard.unwrap_payload(
        {"ok": True, "command": "status", "data": domain}) == domain
    assert dashboard.unwrap_payload(
        {"ok": True, "verb": "status", "rc": 0, "data": domain}) == domain
    # a failure envelope whose data carries no domain facts unwraps to that
    # data (the detail endpoint then says so instead of rendering calm)
    assert dashboard.unwrap_payload(
        {"ok": False, "command": "status",
         "error": {"code": "x", "message": "nope"}, "data": {"a": 1}}) == {"a": 1}
    # a domain payload with its own `data` key is not an envelope
    assert dashboard.unwrap_payload({"data": [1, 2], "pacer": {}}) == \
        {"data": [1, 2], "pacer": {}}
    assert dashboard.unwrap_payload("nope") == {}
    assert dashboard.unwrap_payload(None) == {}


def test_risk_is_a_listed_action():
    assert dashboard.action_argv("risk", {}) == ["risk"]


def test_pipeline_of_an_empty_status_is_unknown_not_ok():
    stages = dashboard._pipeline({}, [], [])
    assert [s["key"] for s in stages] == [
        "briefing", "scope", "orders", "drafts", "queue", "consent",
        "notify", "providers"]
    assert all(s["state"] == "unknown" for s in stages), stages
    assert all(s["n"] is None for s in stages), stages


def test_pipeline_counts_read_and_write_providers_separately():
    """read and write commonly bind the same provider name (browser/browser):
    merging by name would collapse two health answers into one."""
    d = {"read_providers": {"browser": {"ok": False}},
         "write_providers": {"browser": {"ok": True}}}
    stages = {s["key"]: s for s in dashboard._pipeline(d, [], [])}
    assert stages["providers"]["facts"] == {"total": 2, "bad": 1}
    assert stages["providers"]["state"] == "bad"
    assert stages["providers"]["n"] == 1


def test_the_page_draws_the_flow_in_both_languages():
    html = dashboard.page_html("tok-123")
    assert "流程狀態（即時）" in html and "Flow status (live)" in html
    assert "待處理" in html and "Needs you" in html
    assert "tab-attention" in html and "tasks-box" in html


def test_auto_refresh_re_reads_the_detail_not_the_cache():
    """The 15s tick must fetch the deployment detail again: replaying the
    cached detail showed a pipeline frozen at first load while the freshness
    label (driven by the deployments fetch) kept saying 'just updated'."""
    html = dashboard.page_html("tok-123")
    assert "fetchDetail(selected, false)" in html


def test_the_shipped_page_file_loads_and_its_script_parses(tmp_path):
    """The page lives in soc/core/dashboard_page.html (package data), not in
    a Python string any more — pin both halves of that move: the file the
    loader reads is the page, and the script inside it parses as JS."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node not on PATH: the JS syntax check cannot run here")
    html = dashboard.page_html("tok-123")
    assert "流程狀態（即時）" in html, \
        "page_html must serve the shipped file's content"
    js = html.split("<script>", 1)[1].split("</script>", 1)[0]
    f = tmp_path / "dash.js"
    f.write_text(js, encoding="utf-8")
    r = subprocess.run([node, "--check", str(f)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr


def test_the_detail_carries_lists_and_the_pipeline(server, fb):
    """The detail is the status payload trimmed, not re-derived: the lists
    behind the counts travel with them, and the pipeline stages are derived
    from the same dict — a fresh deployment reads rehearsal/off/warn, never
    a fake all-green."""
    from urllib.parse import quote
    port, _ = server
    entry = dashboard.deployments(cfg_of(fb))["deployments"][0]
    status, body = _get(port, "/api/detail?deployment=" + quote(entry["deployment"]))
    assert status == 200
    d = json.loads(body)
    assert d["fetched_at"] > 0
    assert isinstance(d["pending_detail"], list)
    assert isinstance(d["notifications_detail"], list)
    assert isinstance(d["draft_history"], list)
    assert isinstance(d["scope_detail"], list)
    assert d["consent_detail"].keys() >= {"required", "granted", "changed",
                                          "dry_run", "why"}
    assert d["persona_detail"].keys() >= {"id", "goal", "problems"}
    assert d["caps"].keys() >= {"budget_left_today", "daily_comment_cap",
                                "total_daily_cap", "hourly_soft_cap"}
    assert isinstance(d["waiting"], dict)
    stages = {s["key"]: s for s in d["pipeline"]}
    assert set(stages) == {"briefing", "scope", "orders", "drafts", "queue",
                           "consent", "notify", "providers"}
    assert all(s["state"] in ("ok", "warn", "bad", "off", "unknown")
               for s in stages.values())
    # a fresh fixture deployment has agreed to nothing: the consent stage
    # must not claim "live"
    assert stages["consent"]["state"] in ("warn", "off") \
        if stages["consent"]["facts"]["required"] else True
    assert d["dry_run"] is bool(d["dry_run_reasons"]) or not d["dry_run"]
