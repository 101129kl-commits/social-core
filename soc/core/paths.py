"""Self-locating paths. No machine-specific absolute paths anywhere:
repo root = the folder holding the `soc` package (override with SOC_HOME,
the legacy FACEBOOK_HOME, --config or --state). Copying the repo to another machine
therefore needs no edits.

config/config.toml   the ONLY settings file (secrets stay in env vars)
data/                files that ship with the repo (words, seed, presets)
state/               everything produced at runtime (db, profiles, logs)

A wheel install has no repo folder — `data/` may not exist at all — so the
seed files also ship inside the package (`soc/core/seed_data/`, kept
byte-identical to `data/` by test) and `Paths` falls back to them. That
fallback is what makes `init` work from a wheel alone.
"""

import os
from dataclasses import dataclass
from pathlib import Path


def _repo_root():
    """The deployment is a folder: repo root = this package's great-parent.
    SOC_HOME wins; FACEBOOK_HOME is still honoured so an existing deployment keeps
    working while it moves."""
    for var in ("SOC_HOME", "FACEBOOK_HOME"):
        env = os.environ.get(var)
        if env:
            return Path(env).resolve()
    return Path(__file__).resolve().parents[2]


def packaged_seed(*parts):
    """A seed file shipped inside the package (see module docstring).

    The fallback layer for installs without a repo `data/` folder: calling
    code asks the deployment's own copy first and lands here only when it
    is not there.
    """
    return Path(__file__).resolve().parent.joinpath("seed_data", *parts)


def platform_state(state_root: Path, platform: str) -> Path:
    """One folder per platform: a platform's DB, queue, logs and lock live
    beside each other and nowhere else, so one platform cannot disturb
    another (docs/PLAN-v3.md). Shared cross-platform truth is M3."""
    p = Path(state_root) / str(platform)
    p.mkdir(parents=True, exist_ok=True)
    return p


@dataclass(frozen=True)
class Paths:
    repo: Path
    config: Path
    data: Path
    state: Path

    # --- repo-shipped data files -----------------------------------------
    # Each falls back to the packaged copy when the deployment/repo data
    # folder does not carry the file (a wheel install has no data/ at all).
    @property
    def presets(self):
        p = self.data / "presets"
        return p if p.exists() else packaged_seed("presets")

    @property
    def words(self):
        p = self.data / "sensitive_words.txt"
        return p if p.exists() else packaged_seed("sensitive_words.txt")

    @property
    def seed_csv(self):
        p = self.data / "notables_seed.csv"
        return p if p.exists() else packaged_seed("notables_seed.csv")

    @property
    def selectors(self):
        """Optional override file; provider ships versioned defaults."""
        return self.repo / "config" / "selectors.toml"

    @property
    def local_config(self):
        """The machine-written override layer, next to the main config file.

        Verbs (`facebook config set`, `facebook consent grant`) write here rather than
        rewriting config/config.toml: that file is the commented, human-owned
        one, and tomllib is read-only, so rewriting it would throw away the
        explanations that make it worth reading. Layer order is
        local.toml > config.toml > built-in defaults; `facebook config show`
        reports which layer a value came from.
        """
        return self.config.parent / "local.toml"

    @property
    def consent_log(self):
        """Kept separate from the config layer: who agreed to what, when."""
        return self.state / "consent.jsonl"

    # --- runtime state (everything is recreatable except the login) ------
    @property
    def db(self):
        return self.state / "facebook.db"

    @property
    def events_log(self):
        return self.state / "events.jsonl"

    @property
    def audit_log(self):
        return self.state / "audit.jsonl"

    @property
    def work_log(self):
        return self.state / "work.jsonl"

    @property
    def lock(self):
        return self.state / ".lock"

    def profile(self, identity):
        return self.state / "profiles" / identity

    def style_profile(self, identity):
        return self.state / f"style_{identity}.json"

    def ensure(self):
        for p in (self.repo / "config", self.data, self.state):
            Path(p).mkdir(parents=True, exist_ok=True)
        return self


def discover(config=None, state=None, data=None):
    """Resolve the directory layout; --config/--state/--data win over the
    self-located defaults so a container/VM mount point can be explicit.

    An explicit --config without --state defaults to the deployment's own
    state folder (the sibling of the folder holding config.toml: the layout
    `init` creates), NOT to the repo's state/. Defaulting to repo/state
    paired one deployment's config with another deployment's database
    whenever a caller passed --config alone — the common agent shorthand —
    and the ledger then recorded that hybrid pairing, so cross-deployment
    views (the dashboard) showed the wrong deployment's state under the
    right deployment's name.
    """
    repo = _repo_root()
    config_path = (Path(config).expanduser().resolve() if config
                   else repo / "config" / "config.toml")
    if state:
        state_path = Path(state).expanduser().resolve()
    elif config:
        state_path = config_path.parent.parent / "state"
    else:
        state_path = repo / "state"
    return Paths(
        repo=repo,
        config=config_path,
        data=Path(data).expanduser().resolve() if data
        else repo / "data",
        state=state_path,
    )
