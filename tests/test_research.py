"""`research`: the shared queue and the search endpoints.

The knowledge store belongs to one deployment; the queue that rations the
outside world belongs to the machine. These checks pin the split: an order is
claimed only by the deployment that asked, only one search runs at a time, the
gap is enforced in the shared file (so two deployments cannot both spend it),
and the results land in the asker's own knowledge store - never in the queue.
"""
import json

import pytest

import conftest
from soc.core import knowledge, research
from soc.core.config import load as load_config
from soc.core.state import State


@pytest.fixture(autouse=True)
def shared_queue_per_test(tmp_path, monkeypatch):
    monkeypatch.setenv("SOC_RESEARCH", str(tmp_path / "one" / "research.db"))
    yield


def cfg_of(f):
    """The loaded config behind either harness: a Facebook driver or an App."""
    if hasattr(f, "cfg"):
        return f.cfg
    return load_config(str(f.config), state=str(f.state))


DDG_HTML = (
    '<div class="result">\n'
    '  <a class="result__a" href="//duckduckgo.com/l/?uddg='
    'https%3A%2F%2Fexample.com%2Fprice&rut=x">價格表</a>\n'
    '  <a class="result__snippet" href="#">基本方案 300 元</a>\n'
    '</div>\n'
    '<div class="result">\n'
    '  <a class="result__a" href="https://example.com/about">關於</a>\n'
    '  <a class="result__snippet" href="#">公司簡介</a>\n'
    '</div>\n')


def fetch_html(url, *a, **k):
    return DDG_HTML.encode()


# ------------------------------------------------------------------ the queue

def test_html_search_asks_with_a_browser_user_agent(fb):
    """Measured live (2026-12-10): DDG's HTML page anomaly-challenges the
    honest bot UA and returns zero anchors; a browser UA returns results.
    The html search path must send one — feeds keep the honest UA."""
    seen = {}

    def fetch(url, *a, **k):
        seen.update(k.get("headers") or {})
        return DDG_HTML.encode()

    got = research.search(cfg_of(fb), "價格", fetch=fetch)
    assert got["results"], got
    assert seen.get("User-Agent", "").startswith("Mozilla/5.0"), seen


def test_an_order_is_queued_and_read_back(fb):
    cfg = cfg_of(fb)
    out = research.ask(cfg, "群組版規", tag="rule", topic="groups/1")
    row = research.get(out["id"])
    assert row["query"] == "群組版規" and row["state"] == "pending"
    assert row["tag"] == "rule" and row["platform"] == cfg.platform
    assert [r["id"] for r in research.orders()["orders"]] == [out["id"]]


def test_a_deployment_claims_only_its_own_orders(fb):
    a = cfg_of(fb)
    b = cfg_of(conftest.deployment(fb.home.parent, "B"))
    oa = research.ask(a, "from A")
    ob = research.ask(b, "from B")
    got, why = research.claim(a, now=1000.0, gap_s=0)
    assert got and got["id"] == oa["id"], why
    research.finish(oa["id"], ok=True, now=1001.0)
    got, why = research.claim(b, now=1002.0, gap_s=0)
    assert got and got["id"] == ob["id"], why


def test_the_gap_is_enforced_across_deployments(fb):
    """The scarce resource is the machine's search budget: B waits for A."""
    a = cfg_of(fb)
    b = cfg_of(conftest.deployment(fb.home.parent, "B"))
    oa = research.ask(a, "from A")
    research.ask(b, "from B")
    got, _ = research.claim(a, now=1000.0, gap_s=30)
    assert got and got["id"] == oa["id"]
    research.finish(oa["id"], ok=True, now=1001.0)
    got, why = research.claim(b, now=1010.0, gap_s=30)
    assert got is None and "cooldown" in why, why
    got, why = research.claim(b, now=1031.0, gap_s=30)
    assert got is not None, why


def test_one_search_at_a_time(fb):
    a = cfg_of(fb)
    b = cfg_of(conftest.deployment(fb.home.parent, "B"))
    research.ask(a, "from A")
    research.ask(b, "from B")
    got, _ = research.claim(a, now=1000.0, gap_s=0)
    assert got
    got, why = research.claim(b, now=1001.0, gap_s=0)
    assert got is None and "searching right now" in why, why


def test_cancel_touches_only_this_deployments_pending_order(fb):
    a = cfg_of(fb)
    b = cfg_of(conftest.deployment(fb.home.parent, "B"))
    oa = research.ask(a, "from A")
    assert research.cancel(b, oa["id"]) is False
    assert research.cancel(a, oa["id"]) is True
    assert research.get(oa["id"]) is None


def test_finish_closes_only_a_running_order(fb):
    cfg = cfg_of(fb)
    out = research.ask(cfg, "q")
    research.finish(out["id"], ok=True)          # still pending: no effect
    assert research.get(out["id"])["state"] == "pending"
    research.claim(cfg, now=1000.0, gap_s=0)
    research.finish(out["id"], ok=False, error="no endpoint answered")
    row = research.get(out["id"])
    assert row["state"] == "failed" and "no endpoint" in row["error"]


# ------------------------------------------------------------------- search

def test_html_results_are_titles_teasers_and_clean_urls(fb):
    cfg = cfg_of(fb)
    got = research.search(cfg, "價格", fetch=fetch_html)
    assert got["endpoint"] == "ddg"
    assert [r["url"] for r in got["results"]] == [
        "https://example.com/price", "https://example.com/about"]
    assert got["results"][0]["title"] == "價格表"
    assert got["results"][0]["summary"] == "基本方案 300 元"


def test_json_endpoint_reads_the_declared_paths_and_sends_the_token(
        fb, monkeypatch):
    monkeypatch.setenv("EXA_KEY", "sekrit")
    cfg = cfg_of(fb)
    cfg.research_endpoints = [{
        "name": "exa", "kind": "json", "url": "https://api.exa.ai/s?q={q}",
        "token_env": "EXA_KEY", "items_path": "results", "title_path": "t",
        "url_path": "u", "summary_path": "s"}]
    seen = {}

    def fetch(url, *a, **k):
        seen["url"], seen["headers"] = url, k.get("headers") or {}
        return json.dumps({"results": [
            {"t": "One", "u": "https://e.com/1", "s": "first"}]}).encode()

    got = research.search(cfg, "pricing", fetch=fetch)
    assert seen["url"].endswith("q=pricing")
    assert seen["headers"]["Authorization"] == "Bearer sekrit"
    assert got["results"] == [{"title": "One", "url": "https://e.com/1",
                               "summary": "first", "source": "exa"}]


def test_a_failing_endpoint_is_named_and_the_next_one_is_tried(fb):
    cfg = cfg_of(fb)
    cfg.research_endpoints = [
        {"name": "broken", "kind": "html", "url": "https://x/?q={q}"},
        {"name": "ddg", "kind": "html", "url": "https://y/?q={q}"}]

    def fetch(url, *a, **k):
        if url.startswith("https://x/"):
            raise OSError("no route")
        return DDG_HTML.encode()

    got = research.search(cfg, "q", fetch=fetch)
    assert got["endpoint"] == "ddg" and got["results"]
    assert any(e.startswith("broken:") for e in got["errors"]), got["errors"]


# --------------------------------------------------------------- the run

def test_run_stores_results_in_this_deployments_knowledge(fb):
    cfg = cfg_of(fb)
    cfg.research = dict(cfg.research, gap_s=0)
    cfg.research_endpoints = [{"name": "ddg", "kind": "html",
                               "url": "https://y/?q={q}"}]
    st = State(fb.state / "facebook.db")
    research.ask(cfg, "版規", tag="rule", topic="groups/1")
    out = research.run(cfg, st, max_orders=1, now_fn=lambda: 1000.0,
                       fetch=fetch_html)
    assert out["orders"] and out["orders"][0]["results_n"] == 2, out
    rows = knowledge.rows(st)
    assert {r["url"] for r in rows} == {"https://example.com/price",
                                       "https://example.com/about"}
    assert all(r["query"] == "版規" and r["source"] == "ddg" and
               r["tag"] == "rule" and r["topic"] == "groups/1" for r in rows)


def test_run_stops_at_the_cooldown_without_failing(fb):
    cfg = cfg_of(fb)
    cfg.research_endpoints = [{"name": "ddg", "kind": "html",
                               "url": "https://y/?q={q}"}]
    st = State(fb.state / "facebook.db")
    research.ask(cfg, "first")
    research.run(cfg, st, max_orders=1, now_fn=lambda: 1000.0,
                 fetch=fetch_html)
    research.ask(cfg, "second")
    out = research.run(cfg, st, max_orders=1, now_fn=lambda: 1010.0,
                       fetch=fetch_html)
    assert out["orders"] == [] and "cooldown" in out["stopped"], out
