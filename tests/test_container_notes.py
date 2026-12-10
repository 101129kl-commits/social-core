"""`scope classify`: what a container is about, kept beside the allow-list row.

The classification is a separate fact (its own table), so re-adding a
container does not lose it, and it reaches both the payload an agent audits and
the prompt a drafting model reads.
"""
from soc.core import flow, persona
from soc.core.state import State
from soc.core.step import App

CONTAINER = {"key": "groups/1", "kind": "group", "risk": "normal",
             "topic": "爬山揪團", "tags": ["戶外", "北部"]}
GROUP_URL = "https://www.facebook.com/groups/1234567890/"


def test_scope_classify_writes_topic_and_tags(fb):
    r = fb("scope", "add", GROUP_URL)
    assert r.rc == 0, r
    cid = fb("scope", "list", json=True).json["scope"][0]["id"]
    r = fb("scope", "classify", str(cid), "--topic", "爬山揪團",
           "--tag", "戶外", "--tag", "北部", "--confidence", "0.8", json=True)
    assert r.rc == 0, r
    row = fb("scope", "list", json=True).json["scope"][0]
    assert row["topic"] == "爬山揪團"
    assert row["tags"] == "戶外, 北部"
    assert row["confidence"] == 0.8


def test_classifying_a_missing_container_is_refused(fb):
    assert fb("scope", "classify", "999", "--topic", "x").rc != 0


def test_the_classification_survives_the_container_being_re_added(fb):
    fb("scope", "add", GROUP_URL)
    cid = fb("scope", "list", json=True).json["scope"][0]["id"]
    fb("scope", "classify", str(cid), "--topic", "爬山揪團")
    fb("scope", "add", GROUP_URL)                 # updates the same row
    assert fb("scope", "list", json=True).json["scope"][0]["topic"] == "爬山揪團"


def test_none_keeps_a_field_and_an_empty_list_clears_the_tags(fb):
    st = State(fb.state / "facebook.db")
    st.add_container(GROUP_URL)
    key = st.containers()[0]["key"]
    st.set_container_notes(key, topic="T", tags=["a", "b"], confidence=0.5)
    st.set_container_notes(key, tags=[])
    got = st.container_notes(key)
    assert got["topic"] == "T" and got["tags"] == [] and got["confidence"] == 0.5


def test_the_prompt_says_what_the_container_is_about():
    text = persona.render_gen_prompt(
        {"name": "x", "archetype": "", "personality": ""},
        {"kind": "post", "text": "週六要揪團嗎"}, container=CONTAINER)
    assert "主題 爬山揪團" in text, text
    assert "標籤 戶外/北部" in text, text


def test_the_payload_carries_the_classification_for_audit(fb):
    """`tasks --json` is how an outside agent reads the job: a fact the prompt
    used but the payload hid is a fact nobody can audit afterwards."""
    app = App(config=str(fb.config), state=str(fb.state))
    p = flow.gen_payload(app.st, app.cfg,
                         {"id": 1, "kind": "post", "text": "x"},
                         container=CONTAINER)
    assert p["container_topic"] == "爬山揪團"
    assert p["container_tags"] == ["戶外", "北部"]
