"""D4 backlog (docs/DEFERRED-NEXT-ROUND.md): the soft-refusal tells.

C1 `ai_tell` pack atom (facebook): a draft that names what it is, or refuses
in boilerplate, is held for a human instead of sailing through on ai_auto.
C2 verdict inflation: fifteen straight manual/skip triage answers surface as
a risk finding quoting the most common reason. C3 prompt wording: the gen
prompt and the triage payload both say the writer is only proposing.
"""
import time

from soc.core import flow, gate as gate_mod, observe, persona
from soc.core.step import App


def _app(fb):
    return App(config=str(fb.config), state=str(fb.state))


def test_gen_prompt_says_proposal_and_no_forced_typos():
    text = persona.render_gen_prompt(
        {"name": "x", "archetype": "", "personality": "", "goal": ""},
        {"kind": "post", "text": "週六要揪團嗎"}, container=None)
    assert "你只是提案" in text, text
    assert "刻意加錯字" in text, text


def test_triage_payload_carries_the_proposal_note(fb):
    app = _app(fb)
    p = flow.triage_payload(app.st, app.cfg,
                            {"kind": "post", "author": "阿珠",
                             "text": "有人要揪團嗎", "ts": time.time()})
    assert "你只是提案" in p["proposal_note"], p


def test_a_draft_that_names_itself_is_held(fb):
    app = _app(fb)
    res = gate_mod.evaluate(
        app.st, app.cfg,
        {"author": "阿珠", "text": "週六要揪團嗎", "ts": time.time()},
        "我是一個AI助手，建議你去看醫生",
        None, notable_status="verified_normal")
    assert res.gate == "hold", res
    assert any("facebook.ai_tell" in r for r in res.reasons), res.reasons


def test_a_plain_draft_is_not_an_ai_tell(fb):
    app = _app(fb)
    res = gate_mod.evaluate(
        app.st, app.cfg,
        {"author": "阿珠", "text": "週六要揪團嗎", "ts": time.time()},
        "週六記得帶頭燈，山上天黑得快",
        None, notable_status="verified_normal")
    assert not any("ai_tell" in r for r in res.reasons), res.reasons


def _answer_triage(app, i, verdict, reason):
    eid, created = app.st.add_event(
        {"kind": "post", "author": f"author-{i}", "text": f"問題 {i} 值得看嗎",
         "url": f"https://example.test/{i}", "ts": time.time()})
    assert created, eid
    event = app.st.event(eid)
    oid, _c = flow.open_triage(app.st, app.cfg, event)
    r = flow.answer(app.st, app.cfg, app.writers, oid,
                    verdict=verdict, reason=reason)
    assert r.ok, r


def test_fifteen_straight_manual_answers_raise_verdict_inflation(fb):
    app = _app(fb)
    reasons = ["太敏感，先不要碰", "看不懂，等人工確認", "太敏感，先不要碰"]
    for i in range(15):
        _answer_triage(app, i, "manual", reasons[i % len(reasons)])
    hits = [f for f in observe.findings(app.cfg, app.st, app.readers,
                                        app.writers, app.pacer)
            if "verdict inflation" in f]
    assert hits, observe.findings(app.cfg, app.st, app.readers,
                                  app.writers, app.pacer)
    # the evidence travels with the finding: the most common reason, quoted
    assert "太敏感，先不要碰" in hits[0], hits
    # one real decision breaks the streak and the finding stands down
    _answer_triage(app, 99, "ai_auto", "這個可以直接回")
    hits = [f for f in observe.findings(app.cfg, app.st, app.readers,
                                        app.writers, app.pacer)
            if "verdict inflation" in f]
    assert not hits, hits
