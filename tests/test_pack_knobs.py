"""M0.2 ⑥ — a platform's own dials, in the same registry, without the core
knowing the platform exists.

Before this step a pack could contribute a container vocabulary (③), text limits
and gate atoms (④) and an output accent (⑤), but not *settings*. That left two
options, both bad: PTT's push gap lived in `[limits]` — the core hosting one
platform's vocabulary again, which is ③'s leak one layer up — or it lived in a
JSON blob the core passed through without ever validating, explaining,
consenting to, or reporting.

So a pack may now ship `knobs()`, and the section is the pack's own id:
`[ptt] min_push_gap_s`, `[fake] require_board_prefix`. Every door the core has —
`find_path`, `allowed`, `describe`/`explain`, `set`, `show`, type validation, the
consent snapshot, `doctor`, `status`, and the "is this a legal top-level key"
question — reaches those knobs, and the core never names one.

The checks:

1. a pack the core has never heard of contributes a knob, and every door answers
   for it;
2. a pack that writes into someone else's section, or ships a knob whose default
   fails its own type, is refused when it loads;
3. the shipped `fake` pack's dials are visible, settable, and *guarded only where
   the pack said so* — a guarded change re-asks consent and puts the deployment
   into dry-run, through the same machinery as the core's guarded knobs;
4. a written value that fails its type is named where a person reads, and the
   pack falls back to its default rather than inheriting an unusable value —
   because "the platform reads nothing when its own config breaks" is
   indistinguishable from a platform that has nothing to do;
5. `[novel]` under a Facebook deployment is reported as the stale line it is,
   not as a top-level typo;
6. **an ability written beside the manifest is not an ability the deployment
   has** — ④'s text limits were written into both built-in pack modules and read
   by nothing, because the registry points at the class and `getattr` answered
   "absent". The load-time law now says so, and the shipped packs are the test;
7. no core source file contains a pack-contributed key name, with any exception
   listed by file, token and milestone — the same structural scan ③ used for the
   container grammar, because ⑥'s failure mode is exactly ③'s.
"""

import ast
import re
from pathlib import Path

import pytest
from conftest import Facebook, cfg_text

from soc.core import knobs, packs
from soc.core.knobs import BOOL, INT, SECONDS, pack_knob

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "soc" / "core"


class NovelPack:
    """A pack the core has never met, with two dials and one container answer.

    It exists so that "the core does not know this platform" is a fact under test
    rather than a claim: `[novel]` is a section this repository has no opinion
    about, which is what M1's `[ptt]` and M4's `[mastodon]` will be.
    """

    id = "novel"
    display_name = "Novel pack (⑥ conformance rehearsal)"
    voice = "core"

    @staticmethod
    def container_key(raw):
        s = str(raw or "").strip()
        return "" if not s else (s if "/" in s else f"thing/{s}")

    @staticmethod
    def container_prefixes():
        return ("thing/",)

    @staticmethod
    def classify_container(key):
        return {"kind": "thing", "addressable": str(key).startswith("thing/")}

    @staticmethod
    def container_samples():
        return (("thing/a", "thing/a"), ("a", "thing/a"), ("", ""))

    @staticmethod
    def knobs():
        out = {}
        for (sect, key), entry in [
            pack_knob("novel", "min_push_gap_s", SECONDS,
                      "the gap between two irreversible pushes", guarded=True,
                      unit="seconds", default=30,
                      source="soc/platforms/novel/policy.py"),
            pack_knob("novel", "daily_note_limit", INT,
                      "how many notes a day this platform tolerates",
                      guarded=False, default=5,
                      source="soc/platforms/novel/policy.py"),
        ]:
            out.setdefault(sect, {})[key] = entry
        return out


class _NoSectionLaw:
    """A pack that tries to put its dial inside the core's `[limits]`."""

    id = "squatter"
    display_name = "Squatter pack"

    container_key = staticmethod(lambda raw: str(raw or ""))
    container_prefixes = staticmethod(lambda: ("thing/",))
    classify_container = staticmethod(
        lambda key: {"kind": "thing", "addressable": bool(key)})

    @staticmethod
    def knobs():
        (sect, key), entry = pack_knob(
            "limits", "novel_gap_s", INT, "in the wrong house", default=1,
            source="soc/platforms/squatter/policy.py")
        return {sect: {key: entry}}


class _BadDefault:
    """A pack whose own shipped default does not satisfy its own type."""

    id = "mistype"
    display_name = "Mistyped-default pack"

    container_key = staticmethod(lambda raw: str(raw or ""))
    container_prefixes = staticmethod(lambda: ("thing/",))
    classify_container = staticmethod(
        lambda key: {"kind": "thing", "addressable": bool(key)})

    @staticmethod
    def knobs():
        (sect, key), entry = pack_knob(
            "mistype", "gap_s", SECONDS, "a number written as prose",
            default="thirty", source="soc/platforms/mistype/policy.py")
        return {sect: {key: entry}}


class _ForeignReader:
    """A pack whose knob claims a *core* module reads it."""

    id = "ventriloquist"
    display_name = "Ventriloquist pack"

    container_key = staticmethod(lambda raw: str(raw or ""))
    container_prefixes = staticmethod(lambda: ("thing/",))
    classify_container = staticmethod(
        lambda key: {"kind": "thing", "addressable": bool(key)})

    @staticmethod
    def knobs():
        (sect, key), entry = pack_knob(
            "ventriloquist", "gap_s", INT, "claims the pacer obeys it",
            default=1, source="soc/core/pacer.py")
        return {sect: {key: entry}}


@pytest.fixture
def novel_pack():
    packs.register("novel", NovelPack(), replace=True)
    try:
        yield NovelPack
    finally:
        packs.unregister("novel")


class _Shadowed:
    """A manifest class with an ability written beside it, not on it.

    This is ④'s actual bug, rebuilt as a fixture: `module:Class` specs import
    cleanly either way, so nothing but a law distinguishes "the pack ships text
    limits" from "the pack's file mentions text limits".
    """

    id = "shadowed"
    display_name = "Ability written beside the manifest"

    container_key = staticmethod(lambda raw: str(raw or ""))
    container_prefixes = staticmethod(lambda: ("thing/",))
    classify_container = staticmethod(
        lambda key: {"kind": "thing", "addressable": bool(key)})


def _shadowed_module():
    """Put `_Shadowed` in a real module and hang `text_limits` off that module."""
    import sys
    import types
    name = "soc.platforms._shadowed_probe"
    mod = types.ModuleType(name)
    mod.text_limits = lambda: {"default": {"max_chars": 10}}
    # The law only speaks when the manifest came from the module the spec points
    # at — a class imported in from elsewhere has nothing to confess — so the
    # probe states where it lives, which is the one fact being simulated.
    _Shadowed.__module__ = name
    mod.Manifest = _Shadowed
    sys.modules[name] = mod
    return mod, name


def _refuses(manifest, phrase, pid=None):
    """Register, demand that loading fails naming `phrase`, then clean up."""
    pid = pid or manifest.id
    packs.register(pid, manifest, replace=True)
    try:
        with pytest.raises(packs.PackError) as e:
            packs.resolve(pid)
        assert phrase in str(e.value), str(e.value)
    finally:
        packs.unregister(pid)


# ------------------------------------------------------------------- the doors
def test_a_knob_the_core_has_never_heard_of_answers_at_every_door(novel_pack):
    """`explain`, `allowed`, `find_path`, the default, the value: all one table.

    The ⑤ lesson, applied to settings: the door that answers "no such key" about
    a key the build documents, validates and snapshots is the door an operator
    stops believing. `[novel]` was invented by this file, six lines above.
    """
    section, key = knobs.find_path("novel.min_push_gap_s")
    assert (section, key) == ("novel", "min_push_gap_s")
    assert "min_push_gap_s" in knobs.allowed("novel"), knobs.allowed("novel")
    assert "daily_note_limit" in knobs.allowed("novel")

    entry = knobs.describe("novel", "min_push_gap_s")
    assert entry and entry["type"] == SECONDS, entry
    assert entry["default"] == 30, \
        "the default is the pack's, not one the core invented: a number the " \
        "core made up for a platform it has not met is a number nobody agreed to"
    assert entry["guarded"] is True, novel_pack.knobs()
    assert entry["readers"] == "soc/platforms/novel/policy.py", \
        "`explain` points a reader at the code that obeys the dial, so the pack " \
        "has to name its own tree rather than borrow the core's authority"

    # `novel` is not this process's active platform, and asking about its knob is
    # still a question that has an answer — see `_known_sections`.
    assert knobs.allowed("novel") == sorted(
        (packs.knob_table("novel")["novel"])), "one table, every door"


def test_a_pack_that_takes_someone_elses_section_is_refused_when_it_loads():
    """The isolation guarantee, enforced at load rather than in review.

    A pack that could write into `[limits]` could move another platform's send
    cap; two packs that both claimed `[top] min_gap_s` would leave `explain`
    holding one of them with no way to say which. Same ownership rule ④ wrote for
    gate atoms (`<platform>.<atom>`) and ⑤ for the accent.
    """
    _refuses(_NoSectionLaw, "named after the pack itself")
    _refuses(_BadDefault, "its own default")
    _refuses(_ForeignReader, "outside this pack's own tree")


def test_the_pack_knobs_enter_the_consent_snapshot_only_where_the_pack_said_so(
        tmp_path, novel_pack, monkeypatch):
    """Guarded is the pack's call, and the core's machinery does the rest.

    Only the platform knows which of its dials change what gets clicked. And a
    pack that marked all of them guarded would nag somebody into granting
    blindly, which is worse than no gate — so both halves are asserted: the
    guarded one is inside the snapshot the consent hash covers, the unguarded one
    is not.

    The pack has to be the platform this process is **on**. A deployment consents
    to the settings of the site it talks to, not to the union of every pack
    installed in the interpreter — so the test switches platform the way the core
    does without editing a file (`$SOC_PLATFORM`), which is also the door M3's
    cross-platform tooling comes through.
    """
    from soc.core import config as cfg_mod

    assert knobs.is_guarded("novel", "min_push_gap_s")
    assert not knobs.is_guarded("novel", "daily_note_limit")

    conf = tmp_path / "novel.toml"
    conf.write_text(cfg_text(tables_extra='[platform]\nid = "novel"\n'),
                    encoding="utf-8")
    monkeypatch.setenv("SOC_PLATFORM", "novel")
    try:
        cfg = cfg_mod.load(config=str(conf), state=str(tmp_path / "state"))
        assert packs.active_id() == "novel", packs.active_id()
        rows = {(s, k) for s, k in knobs.guarded_keys()}
        assert ("novel", "min_push_gap_s") in rows, sorted(rows)
        assert ("novel", "daily_note_limit") not in rows, sorted(rows)

        snap = knobs.snapshot(cfg)
        assert snap.get("novel.min_push_gap_s") == 30, snap
        assert "novel.daily_note_limit" not in snap, snap
    finally:
        monkeypatch.delenv("SOC_PLATFORM", raising=False)
        cfg_mod.load()                    # leave the process bound where it was


# ------------------------------------------------- the shipped pack, end to end
FAKE_TABLES = '[platform]\nid = "fake"\n[output]\ndialect = "facebook"\n'


def _fake(tmp_path, capsys, extra=""):
    """A deployment on the pack that speaks PTT's accent.

    The `[output] dialect = "facebook"` line is not decoration: the harness reads facebook
    field paths, and ⑤ made switching platform switch the accent too. Writing the
    one line that keeps the old shape is exactly what an operator with an
    existing script would do, so the test does what the operator does instead of
    pretending the two shapes are the same.
    """
    f = Facebook(tmp_path, capsys, cfg_text(tables_extra=FAKE_TABLES + extra))
    f.setup(scope=("board/gossiping",))
    return f


def test_the_shipped_pack_ships_dials_and_every_surface_sees_them(tmp_path,
                                                                  capsys):
    f = _fake(tmp_path, capsys)
    st = f("status", json=True)
    assert st.rc == 0, st
    plat = st.json["platform"]
    assert plat["id"] == "fake" and plat["knob_sections"] == ["fake"], plat
    assert plat["knobs"] == ["min_push_gap_s", "require_board_prefix"], plat

    shown = f("config", "show", json=True)
    assert shown.rc == 0, shown
    keys = {r["key"] for r in shown.json["all"]}
    assert {"fake.min_push_gap_s", "fake.require_board_prefix"} <= keys, \
        "`config show` is the verb whose whole job is 'every knob with its value, " \
        "its default and where that value comes from' — ⑤ caught it blind to " \
        "`[platform]` and `[output]`, and a pack section would have been next"

    doc = f("config", "explain", "fake.require_board_prefix", json=True)
    assert doc.rc == 0, doc
    assert doc.json["guarded"] is False and doc.json["default"] is False, doc.json
    assert "category prefix" in doc.json["why"], doc.json["why"]

    dr = f("doctor", json=True)
    line = next(c["detail"] for c in dr.json["checks"]
                if c["name"] == "platform pack")
    assert "owns 2 dial(s) [fake]" in line, line


def test_a_guarded_pack_knob_re_asks_consent_like_a_core_one(tmp_path, capsys):
    """`30 -> 45` in the same diff screen, and sends stop while it waits.

    This is the sentence ⑥ exists to make true: a setting nobody has met behaves
    like a setting the core has always had, because it went through the same
    registry, the same snapshot and the same dry-run brake — not because the core
    was told about it.
    """
    f = _fake(tmp_path, capsys)
    g = f("config", "set", "fake.min_push_gap_s", "45", json=True)
    assert g.rc == 0, g
    # The fake pack speaks PTT's accent (⑤), so this answer is an envelope and the
    # verb's own facts sit under `data`. Left wrapped on purpose: this deployment
    # is the one place PTT's accent drives a real verb end to end, and that is
    # worth keeping under test rather than smoothing away with a dialect override.
    payload = g.json.get("data", g.json)
    assert payload["guarded"] is True, g.json
    assert payload["next"] == "facebook consent grant", g.json

    c = f("consent", "show", json=True).json
    c = c.get("data", c)
    assert c["pending"] is True and c["dry_run"] is True, c
    row = next((r for r in c["changed"] if r["key"] == "fake.min_push_gap_s"),
               None)
    assert row, c
    assert (row["before"], row["after"]) == (30, 45), row
    assert row["guarded"] is True, row
    assert row["why"], "the diff screen has to say what the number would change, " \
                       "in words a person can decide on"

    human = f("consent", "show")
    assert "min_push_gap_s" in human.out and "45" in human.out, human.out

    f("consent", "grant", "--note", "45 it is", json=True)
    after = f("consent", "show", json=True).json
    after = after.get("data", after)
    assert after["pending"] is False, after
    st = f("status", json=True).json
    st = st.get("data", st)
    assert st["dry_run"] is False, st


def test_a_pack_value_that_cannot_be_used_is_named_and_falls_back(tmp_path,
                                                                   capsys):
    """`min_push_gap_s = "thirty"`: reported, and the platform still runs.

    Two promises, and they pull against each other. The value must be *named*
    where a person reads (`config_problems`, rc 1) — and the pack must still get
    a number, because a platform that reads nothing when one of its own lines is
    wrong looks exactly like a platform that has nothing to do. The fallback is
    the pack's declared default, the same answer a fresh deployment would get,
    which makes the failure loud instead of mysterious.
    """
    f = _fake(tmp_path, capsys, extra="[fake]\nmin_push_gap_s = \"thirty\"\n")
    st = f("status", json=True)
    assert st.rc == 1, st
    assert any("min_push_gap_s" in p for p in st.json["config_problems"]), \
        st.json["config_problems"]
    assert "thirty" in " ".join(st.json["config_problems"]), \
        "name the value, not just the key: a person fixing a file reads the line"

    from soc.core import config as cfg_mod
    cfg = cfg_mod.load(config=str(f.config), state=str(f.state))
    vals = packs.knob_values("fake", cfg=cfg)
    assert vals["min_push_gap_s"] == 30, \
        "the declared default, not an unusable string handed to the platform"
    assert vals["_problems"], "and the refusal is carried, not swallowed"

    fixed = f("config", "set", "fake.min_push_gap_s", "45", json=True)
    assert fixed.rc == 0, fixed
    assert f("status", json=True).json["config_problems"] == [], \
        "the complaint has to go away when the line is fixed, or it stops being " \
        "a diagnosis and becomes wallpaper"


def test_another_platforms_section_is_reported_as_stale_not_as_a_typo(
        tmp_path, capsys, novel_pack):
    """`[novel]` written on a Facebook deployment: a real knob, the wrong
    deployment.

    Saying "no such section" would be the ⑤ lie again — this build documents that
    key, validates it, and would snapshot it if the platform matched. What is
    actually true is that the line does nothing *here*, and that is the sentence
    an operator needs, because the other reading is "my settings are installed
    and working". (A section belonging to a pack this build cannot load at all
    stays a top-level typo, which is right: nothing anywhere defines those keys.)
    """
    f = Facebook(tmp_path, capsys, cfg_text(
        tables_extra='[novel]\nmin_push_gap_s = 45\n'))
    f.setup()
    problems = f("status", json=True).json["config_problems"]
    assert not any("top-level" in p and "novel" in p for p in problems), problems
    assert any("novel" in p and "do nothing here" in p for p in problems), \
        problems


# ------------------------------------------------------------------- the law
def test_an_ability_written_beside_the_manifest_is_not_an_ability():
    """④'s text limits were written into both built-in pack modules and read by
    nothing.

    The registry points at `soc.platforms.fake:Pack`, and ④ appended
    `text_limits()` at module level *under* the class. Everything imported,
    `getattr` answered "absent", the engine asked the manifest, and every test
    stayed green — because each one registered its own fixture pack instead of
    asking whether the shipped pack's contribution was wired at all. A pack that
    ships less than its file claims is ③'s leak in a new costume: the claim is in
    one place and the behaviour in another, and nobody is required to compare
    them. This is the law that compares them, at load, and the two built-in packs
    are the regression test.
    """
    for pid in ("facebook", "fake"):
        m = packs.resolve(pid)
        spec = packs.known()[pid]
        mod = __import__(str(spec).partition(":")[0], fromlist=["Pack"])
        hidden = [name for name in packs.OPTIONAL_CALLABLES
                  if name not in set(dir(m))
                  and callable(getattr(mod, name, None))]
        assert not hidden, \
            f"{pid} defines {hidden}() in {mod.__name__} but its manifest does " \
            f"not expose them; the engine asks the manifest"

    # and the law fires for a pack that repeats the mistake: an ability in the
    # module, none on the class
    mod, name = _shadowed_module()
    packs.register("shadowed", f"{name}:Manifest", replace=True)
    try:
        with pytest.raises(packs.PackError) as e:
            packs.resolve("shadowed")
        assert "does not expose" in str(e.value), str(e.value)
        assert "text_limits" in str(e.value), str(e.value)
    finally:
        packs.unregister("shadowed")
        import sys
        sys.modules.pop(name, None)


def test_the_fake_packs_dials_are_the_offline_proof_of_every_door(tmp_path,
                                                                   capsys):
    """M1's `[ptt]` and M4's `[mastodon]` will look exactly like this.

    Asserting against the *shipped* pack rather than only against fixtures means
    the day somebody moves or renames a real dial, a test says so — and the
    offline suite is the only place any of this can be checked at all until PTT's
    account, password and 2FA prompt are in the picture.
    """
    table = packs.knob_table("fake")
    assert list(table) == ["fake"], table
    assert sorted(table["fake"]) == ["min_push_gap_s", "require_board_prefix"]
    gap = table["fake"]["min_push_gap_s"]
    assert gap["type"] == SECONDS and gap["default"] == 30 and gap["guarded"]
    prefix = table["fake"]["require_board_prefix"]
    assert prefix["type"] == BOOL and prefix["default"] is False
    assert not prefix["guarded"], \
        "one guarded, one not: marking everything guarded trains an operator to " \
        "grant blindly, which is worse than having no gate at all"

    f = _fake(tmp_path, capsys)
    shown = f("config", "show", json=True).json["all"]
    by_key = {r["key"]: r for r in shown}
    assert by_key["fake.min_push_gap_s"]["from"] == "default", \
        "nobody wrote it; the pack did, and `show` says who"
    assert str(by_key["fake.min_push_gap_s"]["default"]) == "30", \
        "the listing prints a value a person reads; the registry keeps the type"


# ------------------------------------------------------- the structural scan
# The core must not know a pack-contributed key name, or ⑥ has just moved ③'s
# leak into a string. These are *executable* string literals, not prose: half of
# this repository's English is prose about PTT boards and Facebook Pages, and a
# scan that shouted at prose would be switched off inside a week.
PACK_KEYS = ("min_push_gap_s", "require_board_prefix")

# (file, token) -> why it may stay, and what owes it. Empty for now: the point of
# ⑥ is that this list stays empty, and a scan whose allowlist is empty fails the
# moment somebody reaches for an exception instead of for the registry.
CORE_PACK_ALLOWLIST: set[tuple[str, str]] = set()


def _string_literals(path):
    """String literals that are *executed*, docstrings excluded.

    The line ③ drew for its container scan, kept: prose in this repository is
    full of the words it forbids elsewhere (`facebook.com`, `board/`, and now a
    dial name somebody used as an example), and a scan that shouts at prose gets
    switched off rather than obeyed. An example in a docstring is not code that
    knows a platform; a string the core compares, prints, or hands to another
    module is.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    doc_nodes = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            first = (node.body[0] if getattr(node, "body", None) else None)
            if isinstance(first, ast.Expr) and \
                    isinstance(first.value, ast.Constant) and \
                    isinstance(first.value.value, str):
                doc_nodes.add(id(first.value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and \
                id(node) not in doc_nodes:
            yield node.value


def test_no_core_file_names_a_pack_contributed_knob():
    hits = []
    for path in sorted(CORE.rglob("*.py")):
        if "__pycache__" in str(path):
            continue
        rel = path.relative_to(REPO).as_posix()
        for text in _string_literals(path):
            for token in PACK_KEYS:
                if token in text and (rel, token) not in CORE_PACK_ALLOWLIST:
                    hits.append((rel, token))
    assert not hits, \
        f"the core names a pack's dial: {sorted(set(hits))} — either put it in " \
        f"the registry like the pack did, or list the exception with a reason " \
        f"and the milestone that owes it away"


def test_the_allowlist_is_not_comfortable():
    """An allowlist row that no longer matches code is a row nobody removed, and
    a stale row in this repo has always meant a rule that quietly stopped
    holding. Written as a separate check so a green scan never hides it.
    """
    for rel, token in CORE_PACK_ALLOWLIST:
        path = REPO / rel
        assert path.exists(), f"{rel} is allowlisted but no longer exists"
        found = any(token in text for text in _string_literals(path))
        assert found, \
            f"{rel} no longer contains {token!r}: the debt was paid, so delete " \
            f"the row rather than letting the exception outlive the reason"


def test_the_registry_never_hard_codes_a_platform_section():
    """`[novel]` and `[ptt]` must be invisible to the core's own tables.

    A section name in `TOP_DEFAULTS`/`TABLE` would mean the core ships an empty
    home for a platform it has not met — the same mistake as a default the core
    invented for a dial it cannot know.
    """
    for sect in ("fake", "novel", "ptt", "mastodon"):
        assert sect not in knobs.TABLE, f"the core pre-declares [{sect}]"
        assert sect not in knobs.CORE_TOP_LEVEL, f"[{sect}] is the core's list"
        assert sect not in knobs.REGISTRY_ONLY_SECTIONS
    # ...and it is still legal to write, because the registry asks the packs
    assert "fake" in knobs.legal_top_level_sections()
