"""Personas above the deployments: one pool, three layers, no leaked goal.

The shared ledger already lives above every deployment (`~/.soc/ledger.db`);
personas used to be two layers — repo presets and one deployment's own state
folder — which made "the same agent on two platforms" impossible without
copying a file by hand. This file pins the third layer and the boundary that
makes it safe: a shared *definition* is visible everywhere, while the active
choice and the `goal set` override stay in the deployment that made them.

Nothing here touches the operator's real `~/.soc/personas`: the env var names
a folder under `tmp_path` for every check.
"""
from __future__ import annotations

import conftest
import pytest

from soc.core import persona


@pytest.fixture(autouse=True)
def shared_pool_per_test(tmp_path, monkeypatch):
    monkeypatch.setenv("SOC_PERSONAS", str(tmp_path / "pool" / "personas"))
    yield


def _write(f, pid="shared_clinic", *, shared=True, **kw):
    fields = ("--name", "阿貞", "--archetype", "夜班護理師",
              "--personality", "慢半拍，短句", "--goal", "把班上完")
    flags = ["--shared"] if shared else []
    return f("persona", "new", pid, *fields, *flags, "--use",
             json=True, **kw)


def test_a_shared_persona_can_be_used_from_another_deployment(tmp_path,
                                                               capsys):
    a = conftest.Facebook(tmp_path / "A", capsys, conftest.cfg_text())
    assert a("init").rc == 0
    r = _write(a)
    assert r.rc == 0, r
    assert r.json["source"] == "shared", r.json
    assert r.json["path"].startswith(str(persona.shared_dir())), r.json

    b = conftest.Facebook(tmp_path / "B", capsys, conftest.cfg_text())
    assert b("init").rc == 0
    listing = b("persona", "list", json=True)
    assert listing.rc == 0, listing
    row = next(p for p in listing.json["personas"] if p["id"] == "shared_clinic")
    assert row["source"] == "shared", row
    assert b("persona", "use", "shared_clinic", json=True).rc == 0
    st = b.status()["persona"]
    assert st["id"] == "shared_clinic" and st["source"] == "shared", st
    assert st["goal"] == "把班上完", st     # the file's own goal came along


def test_a_goal_override_stays_in_the_deployment_that_set_it(tmp_path, capsys):
    a = conftest.Facebook(tmp_path / "A", capsys, conftest.cfg_text())
    assert a("init").rc == 0
    assert _write(a).rc == 0
    b = conftest.Facebook(tmp_path / "B", capsys, conftest.cfg_text())
    assert b("init").rc == 0
    assert b("persona", "use", "shared_clinic", json=True).rc == 0

    g = b("goal", "set", "B 的目的", json=True)
    assert g.rc == 0 and g.json["persona_source"] == "shared", g
    assert b.status()["persona"]["goal"] == "B 的目的"
    assert a.status()["persona"]["goal"] == "把班上完", (
        "a goal is an override in one deployment's state, not a rewrite of the "
        "shared persona's file")
    data = persona.load_persona(persona.shared_persona_path("shared_clinic"))
    assert data["goal"] == "把班上完", data


def test_a_local_persona_wins_over_a_shared_persona_with_the_same_id(
        tmp_path, capsys):
    f = conftest.Facebook(tmp_path / "A", capsys, conftest.cfg_text())
    assert f("init").rc == 0
    assert _write(f, "collide").rc == 0
    assert _write(f, "collide", shared=False).rc == 0
    rows = [p for p in f("persona", "list",
                         json=True).json["personas"] if p["id"] == "collide"]
    assert len(rows) == 1, rows                 # one id, first layer wins
    assert rows[0]["source"] == "custom", rows


def test_a_missing_or_uncreatable_shared_pool_is_not_a_broken_deployment(
        tmp_path, capsys, monkeypatch):
    f = conftest.Facebook(tmp_path / "A", capsys, conftest.cfg_text())
    assert f("init").rc == 0
    assert f("persona", "list", json=True).rc == 0
    # A file where the folder should be: reads skip it, they do not fail the
    # deployment. The rule is the ledger's — an unavailable optional layer is
    # reported as absent, never as permission to misread the local layers.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a folder", encoding="utf-8")
    monkeypatch.setenv("SOC_PERSONAS", str(blocker / "personas"))
    r = f("persona", "list", json=True)
    assert r.rc == 0, r
    assert all(p["source"] != "shared" for p in r.json["personas"]), r.json


def test_the_pool_is_machine_wide_not_platform_wide(tmp_path, capsys,
                                                    monkeypatch):
    text = conftest.cfg_text(tables_extra='[platform]\nid = "ptt"\n')
    f = conftest.Facebook(tmp_path / "PTT", capsys, text)
    assert f("init").rc == 0
    assert persona.shared_dir() == (tmp_path / "pool" / "personas").resolve()
    row = conftest.payload(f("persona", "list", json=True).json)
    assert row["shared_dir"] == str(persona.shared_dir()), row
