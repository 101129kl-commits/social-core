"""M4: a third platform is a manifest, not an edit to the core.

The claim under test is deliberately small. A skeleton pack declares the
facts the engine has no vocabulary of its own for — container grammar, the
nouns a generation prompt uses, the config purposes it may bind, and the voice
it speaks — and a deployment on it can be scoped and patrolled with the
fixture providers. It does NOT claim a reader, a writer, an account or any
live behaviour: a skeleton that pretends to be integrated is how a green
check becomes permission to send somewhere nobody has tried.

The other half is the one this repo keeps having to prove: adding the pack
changed no core file to make it work. The import scan below checks that the
core never imports the platform, and the registry check checks that the pack
arrived through the same spec string every other pack uses.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import conftest

from soc.core import config as config_mod
from soc.core import packs

ROOT = Path(__file__).resolve().parents[1]


def test_the_skeleton_loads_through_the_same_registry_as_the_others():
    m = packs.resolve("mastodon")
    assert m.id == "mastodon" and m.display_name, m
    assert m.voice == "core", (
        "the skeleton has no exit-code contract to claim; the core must not "
        "invent one on its behalf")
    assert packs.known().get("mastodon") == \
        "soc.platforms.mastodon:Pack", packs.known()
    assert packs.origin("mastodon") == "built-in", packs.origin("mastodon")
    assert "container law verified on" in packs.law_note("mastodon"), \
        packs.law_note("mastodon")


def test_the_core_does_not_import_the_pack():
    """A built-in entry in the registry is a spec string, not an import."""
    for path in sorted((ROOT / "soc" / "core").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                assert not name.startswith("soc.platforms.mastodon"), \
                    f"{path.name}:{node.lineno} imports the platform: {name}"


def test_the_pack_owns_its_container_grammar():
    m = packs.resolve("mastodon")
    cases = dict(m.container_samples())
    for raw, want in cases.items():
        got = str(m.container_key(raw) or "")
        assert got == want, (raw, got, want)
        assert str(m.container_key(got) or "") == got, raw  # fixed point
    assert m.classify_container("acct/alice@mastodon.social") == {
        "kind": "account", "addressable": True}
    assert m.classify_container("tag/python") == {
        "kind": "tag", "addressable": True}
    assert m.classify_container("other/host:mastodon.social") == {
        "kind": "other", "addressable": False}
    assert m.classify_container("")["addressable"] is False
    # A Facebook target read here is visible junk, not a whole site to patrol.
    assert m.classify_container(
        m.container_key("https://www.facebook.com/groups/1"))["addressable"] \
        is False


def test_a_purpose_the_core_does_not_have_loads_only_for_this_pack(tmp_path):
    """`[write] toot` is legal here and illegal on the default platform."""
    text = ('identity = "tester"\n'
            '[platform]\nid = "{pid}"\n'
            '[write]\ntoot = "fake"\n')
    f = tmp_path / "mastodon.toml"
    f.write_text(text.format(pid="mastodon"), encoding="utf-8")
    cfg = config_mod.load(config=str(f), env=False)
    assert cfg.platform == "mastodon" and "toot" in cfg.write, cfg.write
    assert "toot" in packs.bind_names("mastodon")["write"]
    assert "toot" not in packs.bind_names("facebook")["write"]

    other = tmp_path / "facebook.toml"
    other.write_text(text.format(pid="facebook"), encoding="utf-8")
    try:
        config_mod.load(config=str(other), env=False)
    except ValueError as e:
        assert "unknown purpose" in str(e) and "toot" in str(e), e
    else:
        raise AssertionError("a Facebook deployment accepted Mastodon's purpose")


def test_a_mastodon_deployment_patrols_offline_with_its_own_words(
        tmp_path, capsys):
    text = conftest.cfg_text(
        tables_extra='[platform]\nid = "mastodon"\n',
        write_extra='toot = "fake"\n')
    f = conftest.Facebook(tmp_path / "M", capsys, text)
    assert f("init").rc == 0
    assert f("persona", "use", "gentle_auntie", json=True).rc == 0
    assert f("scope", "add",
             "https://mastodon.social/@alice", json=True).rc == 0
    scoped = conftest.payload(f("scope", "list", json=True).json)
    rows = scoped.get("scope") or []
    assert any("acct/alice@mastodon.social" in json.dumps(r) for r in rows), \
        scoped

    st = conftest.payload(f("status", json=True).json)
    assert st["platform"]["id"] == "mastodon" and st["platform"]["ok"], \
        st["platform"]
    r = f("step", json=True)
    assert r.rc == 0, r
    body = conftest.payload(r.json)
    tri = f.task("triage")
    assert tri, body
    gen = f.answer(tri["order_id"], verdict="ai_auto",
                   reason="求助").json
    order = conftest.payload(gen)["gen_order"]
    prompt = next(t for t in f.tasks() if t["order_id"] == order)["prompt"]
    assert "嘟文" in prompt and "粉絲團" not in prompt, prompt[:300]

    d = conftest.payload(f("doctor", json=True).json)
    names = [c["name"] for c in d["checks"]]
    assert "skeleton pack" in names, names
    assert "browser selectors" not in names, (
        "a Mastodon deployment must not be asked Facebook's browser question")
