"""The Threads pack: grammar, rows, providers, and the three-layer rule.

Threads is the third real platform and the first one built *after* the split,
so this file is the template a fourth platform follows:

    read/      ThreadsReader    feed / comments / replies / profile
    write/     ThreadsWriter    post / comment / reply
    process/   rows.py          canonical ts, container, marker

Everything here runs offline. The selectors are not measured on a live
account, and the pack says so in `doctor_checks` rather than pretending a
green tick; the tests therefore pin the *contract* (shapes, refusals, wiring),
never a claim about the live DOM.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from soc.core import packs
from soc.core.providers.base import (Action, Ctx, NeedsHuman, ReadUnavailable,
                                     Target, WriteUnsupported)
from soc.platforms.threads import Pack

REPO = Path(__file__).resolve().parents[1]
SPEC = "soc.platforms.threads:Pack"


@pytest.fixture
def threads_pack():
    packs.register("threads", SPEC, replace=True)
    yield "threads"
    packs.unregister("threads")


def _ctx(**opts):
    paths = SimpleNamespace(
        profile=lambda ident: Path("state") / "profiles" / str(ident),
        repo=Path("."),
    )
    return Ctx(identity="personal-1", name="threads", opts=opts, paths=paths,
               tz="Asia/Taipei")


# ------------------------------------------------------------------ grammar
SAMPLES = (
    ("https://www.threads.net/@alice", "profile/alice"),
    ("https://www.threads.com/@alice", "profile/alice"),
    ("https://www.threads.net/@alice/post/Cabc123", "profile/alice"),
    ("@alice", "profile/alice"),
    ("profile/alice", "profile/alice"),
    ("https://www.threads.net/search?q=%23python", "tag/python"),
    ("#python", "tag/python"),
    ("tag/python", "tag/python"),
    ("https://www.threads.net/t/Cabc123", "other/t/cabc123"),
    ("https://www.threads.net/", "other/host:threads.net"),
    ("", ""),
)


@pytest.mark.parametrize("raw,want", SAMPLES)
def test_container_grammar(raw, want):
    assert Pack.container_key(raw) == want
    # the guard and the work orders hand keys back and forth, so the pack must
    # be stable on its own answer
    if want:
        assert Pack.container_key(want) == want


def test_a_post_collapses_onto_its_author_not_a_place_of_its_own():
    assert Pack.container_key("https://www.threads.net/@alice/post/C1") == \
        "profile/alice"
    assert Pack.classify_container("profile/alice") == {
        "kind": "profile", "addressable": True}
    assert Pack.classify_container("tag/python") == {
        "kind": "tag", "addressable": True}
    assert Pack.classify_container("other/t/c1") == {
        "kind": "other", "addressable": False}


def test_permalink_ids_reads_a_threads_post():
    assert Pack.permalink_ids(
        "https://www.threads.net/@alice/post/Cabc123") == ("Cabc123", "")
    assert Pack.permalink_ids("https://www.threads.net/@alice") == ("", "")


def test_the_pack_declares_the_names_a_deployment_may_bind():
    names = Pack.bind_names()
    assert names["read"] == ("feed", "comments", "replies", "profile")
    assert names["write"] == ("comment", "reply", "post")


# -------------------------------------------------------------------- rows
def test_post_row_carries_the_pack_container_and_an_absolute_ts(threads_pack):
    from soc.platforms.threads.process import post_row

    row = post_row({
        "id": "Cabc123", "author": "alice",
        "text": "hello threads", "url": "https://www.threads.net/@alice/post/Cabc123",
        "time": "2026-01-02T03:04:05Z",
    })
    assert row["kind"] == "post"
    assert row["container"] == "profile/alice"
    assert row["external_id"] == "Cabc123"
    assert row["ts"] > 0
    assert row["respond_to"] == "post"
    assert "ts_missing" not in row["raw"]


def test_a_row_with_no_time_is_reported_not_invented(threads_pack):
    from soc.platforms.threads.process import post_row

    row = post_row({"id": "C1", "author": "bob", "text": "no clock",
                    "url": "https://www.threads.net/@bob/post/C1"})
    assert row["ts"] == 0
    assert row["raw"]["ts_missing"] is True, (
        "ts=0 is the honest value; the marker is what the DB contract reads "
        "to refuse a row that would otherwise never expire")


def test_comment_rows_are_flat_and_keep_their_parent(threads_pack):
    from soc.platforms.threads.process import comment_rows

    post = {"id": "C1", "author": "alice", "text": "root",
            "url": "https://www.threads.net/@alice/post/C1",
            "replies": [
                {"id": "C1:aaa", "author": "bob", "text": "first",
                 "time": "2026-01-02T03:04:05Z"},
                {"id": "C1:bbb", "author": "carol", "text": "second"},
            ]}
    rows = comment_rows(post)
    assert [r["text"] for r in rows] == ["first", "second"]
    assert all(r["kind"] == "comment" for r in rows)
    assert all(r["container"] == "profile/alice" for r in rows)
    assert all(r["marker"] == "C1" for r in rows)
    assert rows[0]["ts"] > 0 and rows[1]["ts"] == 0
    assert rows[1]["raw"]["ts_missing"] is True


def test_normalize_uses_threads_grammar_whatever_else_is_bound(threads_pack):
    from soc.platforms.threads.process import normalize

    row = normalize({"author": "alice", "text": "x",
                     "url": "https://www.threads.net/@alice/post/C1"})
    assert row["container"] == "profile/alice", row


# ---------------------------------------------------------------- providers
def test_the_reader_claims_only_read_purposes_and_cannot_send():
    from soc.platforms.threads.read.browser import ThreadsReader

    reader = ThreadsReader(_ctx())
    assert reader.capabilities() == {"feed", "comments", "replies", "profile"}
    assert not hasattr(reader, "send")


def test_the_writer_claims_only_write_kinds_and_cannot_read():
    from soc.platforms.threads.write.browser import ThreadsWriter

    writer = ThreadsWriter(_ctx())
    assert writer.capabilities() == {"page_post", "group_post",
                                     "page_comment", "group_comment",
                                     "reply_comment"}
    assert not hasattr(writer, "read_feed")


def test_the_writer_refuses_an_action_it_cannot_send_before_any_browser():
    from soc.platforms.threads.write.browser import ThreadsWriter

    with pytest.raises(WriteUnsupported):
        ThreadsWriter(_ctx()).send(Action(kind="react", text="x",
                                          target=Target(url="https://x")))


def test_the_writer_asks_a_human_when_the_target_is_missing():
    from soc.platforms.threads.write.browser import ThreadsWriter

    with pytest.raises(NeedsHuman):
        ThreadsWriter(_ctx()).send(Action(kind="page_comment", text="x",
                                          target=Target()))


def test_the_reader_refuses_a_target_it_cannot_turn_into_a_url():
    from soc.platforms.threads.read.browser import ThreadsReader

    with pytest.raises(ReadUnavailable):
        ThreadsReader(_ctx()).read_feed(Target())


def test_profile_and_tag_keys_become_urls_without_a_browser():
    from soc.platforms.threads.read.browser import ThreadsReader

    reader = ThreadsReader(_ctx())
    assert reader._url_for(Target(container="profile/alice")) == \
        "https://www.threads.net/@alice"
    assert "search?q=%23python" in reader._url_for(
        Target(container="tag/python"))


def test_an_unknown_provider_option_is_refused_loudly():
    from soc.core.providers.base import ProviderError
    from soc.platforms.threads.read.browser import ThreadsReader

    with pytest.raises(ProviderError):
        ThreadsReader(_ctx(profile_dr="typo"))


# -------------------------------------------------------------------- pack
def test_the_pack_runs_its_own_login_and_probe_verbs(threads_pack):
    verbs = Pack.tool_verbs()
    assert set(verbs) == {"login", "x-probe"}
    assert all(callable(v) for v in verbs.values())


def test_doctor_says_the_selectors_are_not_measured_yet(threads_pack):
    row = Pack.doctor_checks(None)[0]
    assert row["ok"] is True
    assert "not yet measured" in row["detail"], row


def test_the_pack_does_not_silence_the_three_layer_rule():
    assert not getattr(Pack, "skeleton", False)
    assert not getattr(Pack, "fixture", False)


def test_threads_has_no_account_mode_choice(threads_pack):
    """A/C describe the Facebook scraper; a Threads deployment is not asked."""
    assert not hasattr(Pack, "account_modes"), (
        "declaring account_modes would print a choice about a browser split "
        "Threads does not have")


def test_a_threads_deployment_is_not_asked_about_account_mode(tmp_path):
    from tests.conftest import cfg_text
    from soc.core import config as cfg_mod, doctor
    from soc.core.state import State

    conf = tmp_path / "config.toml"
    conf.write_text(cfg_text(tables_extra='[platform]\nid = "threads"\n'),
                    encoding="utf-8")
    cfg = cfg_mod.load(config=str(conf), state=str(tmp_path / "state"))
    assert cfg.platform == "threads"
    rep = doctor.run(cfg, State(cfg.paths.db, tz=cfg.tz,
                                platform=cfg.platform))
    names = [c["name"] for c in rep["checks"]]
    assert "account mode" not in names, names


def test_the_mode_verb_refuses_a_pack_without_the_choice(threads_pack, tmp_path):
    from tests.conftest import cfg_text
    from soc.core import config as cfg_mod, verbs_setup

    conf = tmp_path / "config.toml"
    conf.write_text(cfg_text(tables_extra='[platform]\nid = "threads"\n'),
                    encoding="utf-8")
    cfg = cfg_mod.load(config=str(conf), state=str(tmp_path / "state"))
    app = SimpleNamespace(cfg=cfg)
    ns = SimpleNamespace(mode=None, json=False)
    with pytest.raises(SystemExit) as e:
        verbs_setup.cmd_mode(app, ns)
    assert e.value.code == 1


def test_threads_is_published_in_the_install_metadata():
    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    platforms = text.split('[project.entry-points."soc.platforms"]')[1]
    platforms = platforms.split("[project.entry-points.")[0]
    assert 'threads = "soc.platforms.threads:Pack"' in platforms
    readers = text.split('[project.entry-points."soc.readers"]')[1]
    readers = readers.split("[project.entry-points.")[0]
    assert "soc.platforms.threads.read.browser:ThreadsReader" in readers
    writers = text.split('[project.entry-points."soc.writers"]')[1]
    writers = writers.split("[project.entry-points.")[0]
    assert "soc.platforms.threads.write.browser:ThreadsWriter" in writers
