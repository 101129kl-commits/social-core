#!/usr/bin/env python3
"""M0.1 port: facebook (D:/fb-tools-2) -> soc (D:/social-core), behaviour unchanged.

Historical tool, kept for provenance. It produced the M0 layout; the current
tree has since split every real platform into `read/`, `write/` and `process/`,
added the `threads` pack, and removed the legacy entry-point groups from the
registry. Do **not** run this against the merged tree: its embedded registry
block and provider specs describe the old layout. The live layout is the one in
`pyproject.toml`, and `tests/test_platform_layers.py` enforces it.

This is deliberately a *mechanical* move: copy the engine into soc/core, move the
Facebook-shaped providers into soc/platforms/facebook, move the test/fixture
providers into soc/platforms/fake, rewrite the import graph, and prove the 59
offline checks still pass. The seam work (per-kind caps, window wrap,
container_key, 3-tier gate, CoreResult/dialect) is M0.2 and comes after a green
baseline commit -- see docs/PLAN-v3.md.

Every rewrite rule below is asserted: if an expected literal is missing the
script fails loudly instead of quietly shipping a half-ported file.
"""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

SRC = Path("D:/fb-tools-2")
DST = Path("D:/social-core")

# ---------------------------------------------------------------- file sets
CORE_TOP = [                      # facebook/*.py -> soc/core/*.py
    "__init__.py", "__main__.py", "cli.py", "config.py", "consent.py",
    "containers.py", "doctor.py", "flow.py", "gate.py", "humanize.py",
    "knobs.py", "lock.py", "notables.py", "notify.py", "observe.py",
    "pacer.py", "paths.py", "persona.py", "readers.py", "refusals.py",
    "rules.py", "scout.py", "state.py", "step.py", "upkeep.py", "util.py",
    "verbs_data.py", "verbs_setup.py", "writers.py",
]
CORE_SHARED = ["shared"]          # facebook/shared/** -> soc/core/shared/**
PACK_FACEBOOK = [                 # facebook/providers/{browser,api} -> pack
    "providers/browser", "providers/api",
]
PACK_FAKE = [                     # fixture/row-import providers -> pack
    "providers/fake.py", "providers/file_import.py",
]
CORE_PROVIDERS = ["providers/base.py", "providers/rowmap.py",
                  "providers/__init__.py"]
SKIP_DIRS = {"__pycache__", ".git", ".venv"}   # rglob paths carry the scanned
SKIP_FILES = {".bak", ".pyc"}                  # directory's own name in .parts


def rel_files(dirpath: Path):
    """Every portable file under dirpath, relative to it."""
    out = []
    for p in sorted(dirpath.rglob("*")):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        if p.suffix in SKIP_FILES:
            continue
        out.append(p.relative_to(dirpath))
    return out


def dst_path(rel_src: str) -> Path:
    """Map a repo-relative source path (under D:/fb-tools-2) to its new home."""
    if rel_src.startswith("facebook/shared/"):
        return DST / "soc/core" / rel_src[len("facebook/"):]
    if rel_src.startswith("facebook/providers/browser") or \
       rel_src.startswith("facebook/providers/api"):
        return DST / "soc/platforms/facebook" / rel_src[len("facebook/"):]
    if rel_src == "facebook/providers/fake.py":
        return DST / "soc/platforms/fake/providers.py"
    if rel_src == "facebook/providers/file_import.py":
        return DST / "soc/platforms/fake/file_import.py"
    if rel_src.startswith("facebook/providers/"):
        return DST / "soc/core" / rel_src[len("facebook/"):]
    if rel_src.startswith("facebook/"):
        return DST / "soc/core" / rel_src[len("facebook/"):]
    if rel_src.startswith("tests/"):
        return DST / rel_src
    return DST / rel_src


# ---------------------------------------------------------------- copy plan
def copy_plan():
    """(source_repo_rel, dst) pairs for everything we port."""
    pairs = []
    for name in CORE_TOP:
        pairs.append((f"facebook/{name}", dst_path(f"facebook/{name}")))
    for d in CORE_SHARED:
        for rf in rel_files(SRC / "facebook" / d):
            pairs.append((f"facebook/{d}/{rf.as_posix()}",
                          dst_path(f"facebook/{d}/{rf.as_posix()}")))
    for d in PACK_FACEBOOK:
        for rf in rel_files(SRC / "facebook" / d):
            pairs.append((f"facebook/{d}/{rf.as_posix()}",
                          dst_path(f"facebook/{d}/{rf.as_posix()}")))
    for f in PACK_FAKE:
        pairs.append((f"facebook/{f}", dst_path(f"facebook/{f}")))
    for f in CORE_PROVIDERS:
        pairs.append((f"facebook/{f}", dst_path(f"facebook/{f}")))
    # the offline suite moves with the code: same acceptance contract, new names
    for rf in rel_files(SRC / "tests"):
        pairs.append((f"tests/{rf.as_posix()}", dst_path(f"tests/{rf.as_posix()}")))
    # shipped data / settings / docs (the human-owned commented config stays
    # human-owned; per-platform split happens in M2)
    for rel in ("config/config.toml", "data/sensitive_words.txt",
                "data/notables_seed.csv", "skill/SKILL.md",
                "docs/PROTOCOL.md", "docs/deploy.md", "docs/live-check.md",
                "docs/checkpoint_decoder.md"):
        # README.md / README.zh-TW.md are handled below (they become legacy docs)
        if (SRC / rel).exists():
            pairs.append((rel, DST / rel))
    for rf in rel_files(SRC / "data" / "presets"):
        pairs.append((f"data/presets/{rf.as_posix()}",
                      DST / "data/presets" / rf))
    if (SRC / "data" / "selector_fixtures").is_dir():
        for rf in rel_files(SRC / "data" / "selector_fixtures"):
            pairs.append((f"data/selector_fixtures/{rf.as_posix()}",
                          DST / "data/selector_fixtures" / rf))
    return pairs


# ------------------------------------------------------------ import rewrites
# core module names, used to rewrite `facebook.<mod>` dotted refs (the alternation
# deliberately omits "db", so the filename literal `facebook.db` survives)
CORE_MODS = (
    "__main__|cli|config|consent|containers|doctor|flow|gate|humanize|knobs|"
    "lock|notables|notify|observe|pacer|paths|persona|readers|refusals|rules|"
    "scout|state|step|upkeep|util|verbs_data|verbs_setup|writers|shared|"
    "providers"
)
RULES_ALL = [
    # dotted module refs first (longest/most specific)
    (r"(?<![\w.\-])facebook\.providers\.browser\b", "soc.platforms.facebook.providers.browser"),
    (r"(?<![\w.\-])facebook\.providers\.api\b", "soc.platforms.facebook.providers.api"),
    (r"(?<![\w.\-])facebook\.providers\.fake\b", "soc.platforms.fake.providers"),
    (r"(?<![\w.\-])facebook\.providers\.file_import\b", "soc.platforms.fake.file_import"),
    # NOTE: the replacement must use a group reference, not `\0` -- in a re.sub
    # replacement `\0` is an *octal escape* (a NUL byte), which is how four files
    # briefly grew a \x00 and pytest died with "cannot contain null bytes".
    (r"(?<![\w.\-])facebook\.providers\.(base|rowmap)\b", r"soc.core.providers.\1"),
    # relative imports inside core that reach a provider that now lives in a pack
    (r"(?m)^(\s*)from \.providers\.browser\b", r"\1from soc.platforms.facebook.providers.browser"),
    (r"(?m)^(\s*)from \.providers\.api\b", r"\1from soc.platforms.facebook.providers.api"),
    # `from facebook import x` / `import facebook`
    (r"(?m)^(\s*)from facebook import ", r"\1from soc.core import "),
    (r"(?m)^(\s*)import facebook\b", r"\1import soc.core as facebook"),
    # remaining dotted refs to core modules
    (rf"(?<![\w.\-])facebook\.({CORE_MODS})\b", r"soc.core.\1"),
    # remaining bare `facebook` used as a package (e.g. `facebook.cli:main` in metadata/doc
    # strings, `facebook/__init__.py`-style specs) -- module-path style comes next
    (r"(?<![\w.\-])facebook\.providers\b", "soc.core.providers"),
    # a module name hidden in a string: `__import__("facebook")` survived every
    # dotted-name rule, so it gets its own
    (r'__import__\("facebook"\)', '__import__("soc.core")'),
    # NOTE: no word boundary here on purpose. In the test the debug label is also
    # printed as part of an f-string that begins `"\nFACEBOOK_PACING_DEBUG ..."`, and
    # `\b` does not match between `n` and `F` (both word characters) -- that is how
    # the variable got renamed while the printed hint still said FACEBOOK_.
    (r"FACEBOOK_PACING_DEBUG", "SOC_PACING_DEBUG"),
    (r"\$FACEBOOK_HOME\b", "$SOC_HOME"),
    # the inherited suite asserts "config explain must name a real module, not a
    # label" by checking the path prefix; the prefix is the thing that legitimately
    # changed in this port, so the assertion follows the new tree (soc/ covers the
    # core and every pack).
    (r'startswith\("facebook/"\)', 'startswith("soc/")'),
    # path-style labels (knobs' "which module reads it", doc comments)
    (r"facebook/providers/browser", "soc/platforms/facebook/providers/browser"),
    (r"facebook/providers/api", "soc/platforms/facebook/providers/api"),
    (r"facebook/providers/fake\.py", "soc/platforms/fake/providers.py"),
    (r"facebook/providers/file_import\.py", "soc/platforms/fake/file_import.py"),
    (r"(?<![\w.\-/])facebook/shared\b", "soc/core/shared"),
    (r"(?<![\w.\-/])facebook/([a-z_]+\.py)", r"soc/core/\1"),
    # the `facebook.providers.(base|rowmap)` rule above left a doubled prefix; fix it
    (r"soc\.core\.providers\.soc\.core\.providers\.", "soc.core.providers."),
]
# providers that moved into a pack: their cross-boundary relative imports become
# absolute (the ones that stay inside the pack keep their relative form)
# providers that moved into a pack: only their *cross-boundary* relative imports
# become absolute. Everything else stays relative -- note `actions/*.py`'s
# `from .base import navigate, ...` refers to the pack's own actions/base.py, so
# a one-dot rule must NOT apply here (it belongs to RULES_FAKE, where it does).
RULES_PACK = [
    (r"(?m)^(\s*)from \.\.\.base import ", r"\1from soc.core.providers.base import "),
    (r"(?m)^(\s*)from \.\.base import ", r"\1from soc.core.providers.base import "),
    (r"(?m)^(\s*)from \.\.rowmap import ", r"\1from soc.core.providers.rowmap import "),
    (r"(?m)^(\s*)from \.\.\.([a-z_]+) import ", r"\1from soc.core.\2 import "),
]
# the fake pack imports core, never the facebook pack (its own modules are
# siblings, so a one-dot rule here is safe and needed)
RULES_FAKE = [
    (r"(?m)^(\s*)from \.\.([a-z_]+) import ", r"\1from soc.core.\2 import "),
    (r"(?m)^(\s*)from \.base import ", r"\1from soc.core.providers.base import "),
    (r"(?m)^(\s*)from \.rowmap import ", r"\1from soc.core.providers.rowmap import "),
]


def rewrite(text: str, rules) -> str:
    for pat, rep in rules:
        text = re.sub(pat, rep, text)
    return text


# ------------------------------------------------------- hand-written patches
def replace_once(text: str, old: str, new: str, label: str) -> str:
    if old not in text:
        raise SystemExit(f"FATAL: expected literal for {label} not found:\n{old[:200]}")
    if text.count(old) != 1:
        raise SystemExit(f"FATAL: {label} matches {text.count(old)} times, want 1")
    return text.replace(old, new)


REGISTRY_BLOCK = '''GROUP = {"read": "soc.readers", "write": "soc.writers",
         "notify": "soc.notifiers"}
# The distribution this repo grew out of published these group names; a
# third-party provider installed against the old name keeps working (a name
# found in both spells itself once, and the new group wins).
LEGACY_GROUPS = {"read": "facebook.readers", "write": "facebook.writers",
                 "notify": "facebook.notifiers"}

# Providers live in platform packs now: the core knows the *names* it ships
# with, never what a Playwright page or a Graph id is.
BUILTIN = {
    "read": {
        "fake": "soc.platforms.fake.providers:FakeReader",
        "file_import": "soc.platforms.fake.file_import:FileImportReader",
        "browser": "soc.platforms.facebook.providers.browser:BrowserReader",
        "api": "soc.platforms.facebook.providers.api:ApiReader",
    },
    "write": {
        "fake": "soc.platforms.fake.providers:FakeWriter",
        "browser": "soc.platforms.facebook.providers.browser:BrowserWriter",
        "api": "soc.platforms.facebook.providers.api:ApiWriter",
    },
    "notify": {
        "json": "soc.core.notify:JsonNotifier",
        "stdout": "soc.core.notify:StdoutNotifier",
    },
}
'''

PATHS_ROOT = '''def _repo_root():
    """The deployment is a folder: repo root = this package's great-parent.
    SOC_HOME wins; FACEBOOK_HOME is still honoured so an existing deployment keeps
    working while it moves."""
    for var in ("SOC_HOME", "FACEBOOK_HOME"):
        env = os.environ.get(var)
        if env:
            return Path(env).resolve()
    return Path(__file__).resolve().parents[2]
'''


def patch_registry(text: str) -> str:
    """Replace the GROUP + BUILTIN literals (and add the legacy-group map)."""
    start = text.index("GROUP = {")
    end = text.index("\n}\n", text.index('"stdout":', start)) + 3
    return text[:start] + REGISTRY_BLOCK + text[end:]


def patch_entry_points_lookup(text: str) -> str:
    """Make the entry-point scan read both group names (new wins)."""
    old = '''    try:
        from importlib.metadata import entry_points
        eps = entry_points()
        group = GROUP[kind]
        found = (eps.select(group=group) if hasattr(eps, "select")
                 else eps.get(group, []))
        for ep in found or []:'''
    new = '''    try:
        from importlib.metadata import entry_points
        eps = entry_points()
        group = GROUP[kind]
        legacy = LEGACY_GROUPS.get(kind, "")
        for grp in (legacy, group):        # new group last: it wins clashes
            if not grp:
                continue
            found = (eps.select(group=grp) if hasattr(eps, "select")
                     else eps.get(grp, []))
            for ep in found or []:'''
    text = replace_once(text, old, new, "entry-point two-group scan")
    # and re-indent the body of the old single-loop tail
    old_tail = '''            out[ep.name] = f"{ep.module}:{ep.attr}" if not getattr(
                ep, "value", "") else ep.value
    except Exception:
        pass'''
    new_tail = '''                out[ep.name] = f"{ep.module}:{ep.attr}" if not getattr(
                    ep, "value", "") else ep.value
    except Exception:
        pass'''
    return replace_once(text, old_tail, new_tail, "entry-point loop tail")


PATCHES = {
    # M0.2 debt, stated where it bites: `login` / `x-probe` are Facebook-only
    # verbs, so the core must not import the browser provider by module path.
    # Until the pack supplies its own verbs + doctor checks, the import goes to
    # the pack explicitly -- visible in one line, not hidden behind a fallback.
    "soc/core/verbs_setup.py": [
        ("from .providers import browser as browser_provider",
         "from soc.platforms.facebook.providers import browser as "
         "browser_provider   # M0.2: becomes a facebook-pack verb + doctor "
         "check; the core must not know this module"),
    ],
    "soc/core/providers/__init__.py": [
        ('[project.entry-points."soc.core.readers"]',
         '[project.entry-points."soc.readers"]'),
        ('[project.entry-points."soc.core.writers"]',
         '[project.entry-points."soc.writers"]'),
    ],
    "soc/core/paths.py": [(
        '''def _repo_root():
    env = os.environ.get("FACEBOOK_HOME")
    return Path(env).resolve() if env else Path(__file__).resolve().parents[1]''',
        PATHS_ROOT.strip() + '''


def platform_state(state_root: Path, platform: str) -> Path:
    """One folder per platform: a platform's DB, queue, logs and lock live
    beside each other and nowhere else, so one platform cannot disturb
    another (docs/PLAN-v3.md). Shared cross-platform truth is M3."""
    p = Path(state_root) / str(platform)
    p.mkdir(parents=True, exist_ok=True)
    return p'''),
    # the module docstring still described the old depth (parents[1]) and the
    # old env var; `replace_once` keeps that honest rather than stale
    ('''repo root = this package's parent (override with FACEBOOK_HOME, --config or
--state). Copying the repo to another machine therefore needs no edits.''',
     '''repo root = the folder holding the `soc` package (override with SOC_HOME,
the legacy FACEBOOK_HOME, --config or --state). Copying the repo to another machine
therefore needs no edits.''')],
    "soc/core/config.py": [(
        "# FACEBOOK_HOME relocates runtime data; resolve() is repo-relative",
        "# SOC_HOME (or the legacy FACEBOOK_HOME) relocates runtime data; "
        "resolve() is repo-relative")],
    # knobs.py's module labels are path-style by convention (PACE = "facebook/pacer.py"),
    # so the generic facebook/ -> soc/core/ and facebook/providers/browser -> pack rules
    # already produce the right label there; nothing hand-written needed.
}


def apply_patches(rel_out: str, text: str) -> str:
    for old, new in PATCHES.get(rel_out, []):
        text = replace_once(text, old, new, rel_out)
    return text


# ------------------------------------------------------------------- writes
NEW_FILES = {
    "soc/__init__.py": '''"""social-core: a platform-neutral engagement core plus platform packs.

One distribution holds the deterministic engine (queue, pacer, budgets,
windows, gate, consent, work orders, observation) and N platform packs. Each
platform does three jobs and only three: ingest content, prepare replies
through work orders (the brain lives outside the tool), and send replies back
through the paced queue. State is isolated per platform, with one small shared
ledger for identity, consent grants and the cross-platform daily total.

The first cut is a port of facebook v2.0.0 (docs/PLAN-v3.md); PTT lands in M1.
See docs/DEFERRED-NEXT-ROUND.md for what this round deliberately left out.
"""

__version__ = "3.0.0.dev0"
''',
    "soc/core/__init__.py": '''"""The platform-neutral core: scout/round, work orders, gate, pacer, scope,
observation, consent. It contains no model and no platform knowledge.

The engine never calls an LLM: every judgement arrives from outside as an
answer to a work order, and every action leaves through the paced queue.
See docs/PLAN-v3.md (and docs/PROTOCOL.md for the inherited contract).
"""

__version__ = "3.0.0.dev0"
''',
    "soc/core/__main__.py": '''"""`python -m soc.core` — the same CLI, without installing a console script.

A deployment that has not run `pip install -e .` yet (a fresh VM, a copied
folder) still has to be able to say `doctor`. argparse's prog name stays `facebook`
either way, so the two spellings stay interchangeable in the docs until the
platform-scoped names land (M2).
"""

import sys

from soc.core.cli import main

if __name__ == "__main__":
    sys.exit(main())
''',
    "soc/platforms/__init__.py": '''"""Platform packs: three jobs per platform, one registration per pack.

A pack owns ① ingest (what it reads and how), ② reply preparation (its prompt,
gate atoms, text limits, person registry) and ③ publishing (its action kinds,
pace class, capabilities, send). It also declares its knobs, its guarded knobs
(for consent), its doctor checks and the presentation it answers its agents
with (verbs + JSON envelope + rc table). Packs never touch each other's state;
the core never learns what a Playwright page, a Graph id or a Big5 byte is.

Registry: entry-point group "soc.platforms" plus the built-in table below.
"""

BUILTIN = {
    "facebook": "soc.platforms.facebook:Pack",
    "fake": "soc.platforms.fake:Pack",
}
GROUP = "soc.platforms"

# M0.1 shipped the engine (port of facebook v2.0.0). These are the milestones this
# tree is being built in -- see docs/PLAN-v3.md, kept here so `import soc` and
# the CLIs can say where the build is.
MILESTONES = {
    "M0.1": "port facebook into soc/core + packs, 59 offline checks green",
    "M0.2": "seams: per-kind caps, window wrap, container_key, 3-tier gate, "
            "CoreResult + dialect, config namespaces",
    "M1": "ptt pack: ingest -> work orders -> PyPtt writer with read-back",
    "M2": "facebook pack: providers, scope, notables, consent, persona",
    "M3": "shared layer: identities, consent index, cross-platform soft cap",
    "M4": "mastodon skeleton pack proves extensibility (conformance suite)",
    "M5": "skills + docs",
}
''',
    "soc/platforms/facebook/__init__.py": '''"""Facebook pack (arrives in M2). M0.1 only parks the providers here.

The provider implementations below are the ones facebook shipped (browser + Graph
API). The pack manifest (capabilities, prompt, gate atoms, person statuses,
pace classes, presentation/verbs, doctor checks) is M2's job; until then the
core keeps calling providers by name through soc.core.providers.
"""

id = "facebook"
display_name = "Facebook (groups, Pages, profile)"

PACK_PATH = id
''',
    "soc/platforms/fake/__init__.py": '''"""The `fake` + `file_import` providers: scripted stand-ins for a real platform.

They are a pack (not core) on purpose: the whole suite runs offline through
them, and a platform pack that cannot be simulated cannot be trusted. They
ship the same interfaces a real platform must ship, which is what makes the
conformance suite (M4) meaningful.
"""

id = "fake"
display_name = "Scripted fixture platform (tests, dry deployments)"
''',
    "soc/platforms/facebook/providers/__init__.py": '''"""Facebook providers: `browser` (Playwright) and `api` (Graph).

Both speak the core's neutral shapes (canonical rows in, Action out) and both
live in the pack: the core never imports Playwright or requests.
"""
''',
    ".gitattributes": ("* text=auto\n*.py text eol=lf\n*.toml text eol=lf\n"
                       "*.md text eol=lf\n*.json text eol=lf\n"
                       "*.jsonl text eol=lf\n*.html text eol=lf\n"
                       "*.xml text eol=lf\n*.txt text eol=lf\n"
                       "*.png binary\n*.jpg binary\n"),
    ".gitignore": ("__pycache__/\n*.pyc\n.pytest_cache/\n.venv/\n*.egg-info/\n"
                   "build/\ndist/\n.env\nstate/*\n!state/.gitkeep\n"
                   "skills/ptt/.venv/\n*.local.json\n_tmp/\n"),
    "state/.gitkeep": "",
    "pyproject.toml": '''[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "social-core"
version = "3.0.0.dev0"
description = "Platform-neutral engagement core: paced queues, gates, consent and work orders, with the intelligence outside the tool; platform packs add ingest and publishing"
readme = "README.md"
requires-python = ">=3.11"
license = { text = "MIT" }
dependencies = [
  "requests>=2.28",   # the Graph API provider (facebook pack)
]

# Optional extras pull each platform's heavyweight dependency, so a PTT-only
# deployment never downloads Chromium and a Facebook-only one never installs
# PyPtt. `playwright` is imported lazily by the browser provider, and
# `doctor` still runs offline before any of this is installed.
[project.optional-dependencies]
facebook = ["playwright>=1.40"]
ptt = ["PyPtt==2.3.19"]
test = ["pytest>=7"]

# One console script per platform voice (docs/PLAN-v3.md): `facebook` keeps the
# 28 verbs and rc 0/1/2/5, `ptt` keeps its 21 subcommands and rc 0/1/2/3/4,
# `soc` reads the shared cross-platform ledger. `ptt`/`soc` appear when their
# milestones land (M1/M3); declaring them now would break `pip install -e .`.
[project.scripts]
facebook = "soc.core.cli:main"

# A pack registers one name in "soc.platforms"; a third party can also add a
# reader/writer to an existing platform by registering in the same groups the
# built-ins use, with no core edit. No silent fallback: a binding that cannot
# serve its purpose is a red `doctor` line.
[project.entry-points."soc.platforms"]
facebook = "soc.platforms.facebook:Pack"
fake = "soc.platforms.fake:Pack"

[project.entry-points."soc.readers"]
fake = "soc.platforms.fake.providers:FakeReader"
file_import = "soc.platforms.fake.file_import:FileImportReader"
browser = "soc.platforms.facebook.providers.browser:BrowserReader"
api = "soc.platforms.facebook.providers.api:ApiReader"

[project.entry-points."soc.writers"]
fake = "soc.platforms.fake.providers:FakeWriter"
browser = "soc.platforms.facebook.providers.browser:BrowserWriter"
api = "soc.platforms.facebook.providers.api:ApiWriter"

[project.entry-points."soc.notifiers"]
json = "soc.core.notify:JsonNotifier"
stdout = "soc.core.notify:StdoutNotifier"

[tool.setuptools.packages.find]
include = ["soc*"]

[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-q"
# tests import soc straight from the repo (an editable install also works,
# but the suite must run with nothing installed at all)
pythonpath = ["."]
''',
}

README = '''# social-core — 平台中立核心 + 三段式平台 pack（开发中）

把 `D:/fb-tools-2`（facebook v2.0.0）与 `D:/ptt-skill`（PTT skill 0.1.0）拆成
**一个确定性核心**加 **N 個平台 pack**。每個平台只負責三件事:
**① 抓內容 → ② 用 work order 準備回覆(大脑在工具外面)→ ③ 透過排程佇列傳回平台**。

- 實作契約:`docs/PLAN-v3.md`（decision-complete;範圍外的东西在
  `docs/DEFERRED-NEXT-ROUND.md`）
- 繼承下來的行為契約:`docs/PROTOCOL.md`（facebook 的 8 步一輪、28 動詞、rc 0/1/2/5）
- 舊的兩顆樹(`D:/fb-tools-2`、`D:/ptt-skill`)依計畫**凍結不改**,只当參考。

## 目前進度（`python -c "import soc.platforms as p; print(p.MILESTONES['M0.1'])"`）
| 里程碑 | 內容 | 狀態 |
|---|---|---|
| M0.1 | facebook 引擎搬進 `soc/core`、providers 進 packs、import/entry-points 改路徑 | 本輪 |
| M0.2 | 縫隙:per-kind 額度、跨午夜視窗、`container_key()` 外化、gate 三档、`CoreResult`+dialect、config 命名空間 | 待做 |
| M1 | PTT pack（抓取 → triage/gen → PyPtt 寫入 + 回讀驗證） | 待做 |
| M2 | Facebook pack（providers/scope/notables/consent/persona） | 待做 |
| M3 | 共用層(identities、consent 索引、跨平台當日軟上限) | 待做 |
| M4 | `mastodon` 骨架 pack 用 conformance 證明「新增平台不動核心」 | 待做 |
| M5 | SKILL.md 與文件 | 待做 |

## 現在能跑什麼
```bash
python -m pytest -q                 # 59 項離線檢查（facebook 的原收殘不動）
python -m soc.core doctor --json    # 免安裝、離線:缺什麼列什麼
pip install -e .                    # 裝好後才有 `facebook` 這支指令
```

## 隔離模型（已定,勿動）
每平台 `state/<platform>/`(自己的 DB / queue / 節奏 / gate 規則 / 同意紀錄)
＋ `state/shared/`(identity 登記、同意索引、當日跨平台發送總量=軟上限)。
跨平台總量是「第二個 `Budget` 實例指向共用 DB」,不是新抽象。
'''


def write_text(p: Path, text: str):
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return p


def main():
    if not (SRC / "facebook").is_dir():
        raise SystemExit(f"source tree not found: {SRC}")
    DST.mkdir(parents=True, exist_ok=True)

    pairs = copy_plan()
    moved = 0
    for rel_src, dst in pairs:
        src = SRC / rel_src
        if not src.exists():
            print(f"  SKIP (missing): {rel_src}")
            continue
        text = open(src, encoding="utf-8", newline="").read()
        is_py = dst.suffix == ".py"
        if is_py:
            rules = list(RULES_ALL)
            if "/platforms/facebook/" in dst.as_posix():
                rules = RULES_PACK + rules
            elif "/platforms/fake/" in dst.as_posix():
                rules = RULES_FAKE + rules
            text = rewrite(text, rules)
            text = apply_patches(dst.relative_to(DST).as_posix(), text)
            if dst.name == "__init__.py" and \
               dst.relative_to(DST).as_posix() == "soc/core/providers/__init__.py":
                text = patch_registry(text)
                text = patch_entry_points_lookup(text)
        if dst.suffix == ".toml" and dst.name == "config.toml":
            text = rewrite(text, [(r"facebook/providers/browser",
                                   "soc/platforms/facebook/providers/browser")])
        write_text(dst, text)
        moved += 1

    for rel, text in NEW_FILES.items():
        write_text(DST / rel, text)
    # this tree's README is the build status; the inherited facebook READMEs become
    # legacy docs (their language links point at each other, keep the pair)
    write_text(DST / "README.md", README)
    for rel, out in (("README.md", "docs/legacy-fb2-README.md"),
                     ("README.zh-TW.md", "docs/legacy-fb2-README.zh-TW.md")):
        src = SRC / rel
        if src.exists():
            write_text(DST / out, rewrite(src.read_text(encoding="utf-8"),
                                          RULES_ALL))
            if out.endswith(".md") and "legacy" in out:
                p = DST / out
                t = p.read_text(encoding="utf-8")
                note = ("> **歷史文件**:這是 `D:/fb-tools-2`(facebook v2.0.0)的原始 "
                        "README,原樣搬進 `docs/`,只改模組路徑。現行入口與進度見 "
                        "repo 根目錄的 `README.md`,實作契約見 `docs/PLAN-v3.md`。\n\n")
                lines = t.split("\n")
                insert_at = 1 if lines and lines[0].startswith("# ") else 0
                lines.insert(insert_at, note.rstrip("\n"))
                p.write_text("\n".join(lines), encoding="utf-8", newline="\n")

    # sanity: nothing in the new tree may still mention the old package path
    leftovers = []
    allowed = ("facebook.readers", "facebook.writers", "facebook.notifiers")  # legacy EP groups
    for p in DST.rglob("*.py"):
        if any(part in SKIP_DIRS for part in p.parts) or \
           p.relative_to(DST).parts[0] == "tools":   # this script names the old paths
            continue
        t = p.read_text(encoding="utf-8")
        for m in re.finditer(r"(?<![\w.\-])(?:facebook\.(?:" + CORE_MODS +
                             r")\b|from facebook\b|import facebook\b)", t):
            if m.group(0) in allowed:
                continue
            leftovers.append(f"{p.relative_to(DST)}: {m.group(0)}")
    print(f"portable files written: {moved}")
    print(f"new files written: {len(NEW_FILES) + 2}")
    if leftovers:
        print("LEFTOVER old refs (should be none):")
        for ln in leftovers[:20]:
            print("  " + ln)
    else:
        print("no leftover old package refs")
    return 0 if not leftovers else 1


if __name__ == "__main__":
    sys.exit(main())
