"""Deployment layout resolution (`soc/core/paths.py::discover`).

Regression (live 2026-12-11): `--config <deployment>` without `--state`
defaulted the state dir to the REPO's state/, pairing one deployment's
config with another deployment's database. The ledger recorded that
hybrid pairing, and the dashboard then showed the wrong deployment's
state (no consent, no persona, repo profiles) under the right
deployment's name.
"""
from soc.core import paths as paths_mod


def test_config_without_state_resolves_the_sibling_state(tmp_path):
    cfg = tmp_path / "dep" / "config" / "config.toml"
    p = paths_mod.discover(config=str(cfg))
    assert p.state == cfg.resolve().parent.parent / "state"
    assert p.config == cfg.resolve()


def test_explicit_state_still_wins(tmp_path):
    cfg = tmp_path / "dep" / "config" / "config.toml"
    other = tmp_path / "elsewhere"
    p = paths_mod.discover(config=str(cfg), state=str(other))
    assert p.state == other.resolve()


def test_no_config_keeps_the_repo_default():
    p = paths_mod.discover()
    assert p.state == p.repo / "state"
    assert p.config == p.repo / "config" / "config.toml"
