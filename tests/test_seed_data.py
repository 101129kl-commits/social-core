"""Seed files ship twice: repo `data/` (canonical, editable) and packaged
`soc/core/seed_data/` (what a wheel install falls back to). A wheel has no
repo folder, so `init` used to die on a missing notables seed — these checks
pin the fallback and keep the two copies byte-identical, so editing `data/`
without syncing the packaged copy fails here instead of in a customer's
first `init`.
"""
from pathlib import Path

from soc.core import persona
from soc.core.paths import Paths, packaged_seed
from soc.core.step import App

ROOT = Path(__file__).resolve().parents[1]
FILES = ["notables_seed.csv", "sensitive_words.txt"]


def test_packaged_seed_matches_the_repo_data():
    for name in FILES:
        want = (ROOT / "data" / name).read_bytes()
        got = packaged_seed(name).read_bytes()
        assert got == want, (
            f"{name} drifted: sync soc/core/seed_data/{name} from data/{name}")
    repo_presets = {p.name for p in (ROOT / "data" / "presets").glob("*.toml")}
    packaged = {p.name for p in packaged_seed("presets").glob("*.toml")}
    assert packaged == repo_presets, (packaged ^ repo_presets)
    for name in sorted(repo_presets):
        want = (ROOT / "data" / "presets" / name).read_bytes()
        got = (packaged_seed("presets") / name).read_bytes()
        assert got == want, f"presets/{name} drifted from data/presets/"
    # the campaign template ships the same way (M7.1): a wheel install has
    # no repo data/ folder, and `soc campaign new` needs the template to
    # write a definition from
    repo_campaigns = {p.name for p in (ROOT / "data" / "campaigns").glob("*.toml")}
    packaged = {p.name for p in packaged_seed("campaigns").glob("*.toml")}
    assert packaged == repo_campaigns, (packaged ^ repo_campaigns)
    for name in sorted(repo_campaigns):
        want = (ROOT / "data" / "campaigns" / name).read_bytes()
        got = (packaged_seed("campaigns") / name).read_bytes()
        assert got == want, f"campaigns/{name} drifted from data/campaigns/"


def test_paths_fall_back_to_the_packaged_seed(tmp_path):
    """No data/ folder at all (the wheel case): every seed lookup lands on
    the packaged copy, and the seed actually seeds."""
    paths = Paths(repo=tmp_path, config=tmp_path / "config.toml",
                  data=tmp_path / "missing-data",
                  state=tmp_path / "state")
    assert paths.seed_csv.exists(), paths.seed_csv
    assert paths.words.exists(), paths.words
    assert paths.presets.exists(), paths.presets
    assert list(paths.presets.glob("*.toml")), paths.presets

    from soc.core.state import State
    st = State(str(tmp_path / "state" / "facebook.db"))
    try:
        seeded = st.seed_notables(str(paths.seed_csv))
        rows = [ln for ln in paths.seed_csv
                .read_text(encoding="utf-8").splitlines()[1:] if ln.strip()]
        assert seeded == len(rows), (seeded, len(rows))
    finally:
        st.close()


def test_persona_list_sees_packaged_presets_without_a_data_dir(fb, tmp_path):
    app = App(config=str(fb.config), state=str(fb.state))
    app.cfg.paths = Paths(repo=tmp_path, config=tmp_path / "config.toml",
                          data=tmp_path / "missing-data",
                          state=tmp_path / "state")
    ids = {row["id"] for row in persona.list_presets(app.cfg)}
    assert "gentle_auntie" in ids, ids
    assert "citizen_uncle" in ids, ids
