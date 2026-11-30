"""M0.2 ③ — the engine is not allowed to own one platform's vocabulary.

Before this step the core hardcoded Facebook's container grammar in three places
(`containers.py`, the scope guard in `writers.py`, the derived container kind in
`state.py`). The interesting part is not that a second platform was unsupported
— it is that a second platform was *misread with confidence*: a PTT board hint
came out as `page/board`, and every PTT article collapsed onto
`other/host:ptt.cc`, so the scope guard could no longer say "this board only",
the per-container cooldown was blind, and `find --container` could not name a
board. Nothing raised; the numbers just meant something else.

These checks are the walls around that:

1. the core contains no container grammar at all, with any leftover listed by
   file, line, token and the milestone that owes it a move — the debt is a list
   a reader can read, not a rumour;
2. the core does not *import* a platform module, except two named debts;
3. a pack that cannot answer the container questions is refused when it is
   loaded, not on the third `scope add` of the first live evening;
4. an unknown platform id is an error that names the alternatives — the engine
   never falls back to "the platform that happened to work";
5. the same target under two grammars, side by side, including the collapse the
   old arrangement produced;
6. a pack the core has never heard of drives `scope add`, the scope guard and
   row ingest end to end — the actual proof the seam is real (and M4's mastodon
   skeleton in miniature);
7. switching platform underneath an existing scope table warns, and re-asks
   consent, instead of going quiet;
8. the dial is explained, guarded, and its default agrees with the registry's;
9. a `doctor` row comes from the pack that has the thing to check, and a badly
   declared hook costs one row rather than the whole report;
10. the words a prompt says out loud come from the pack too - a PTT writer is
   not told to write a 貼文 into a 粉絲團.
"""

import ast
import io
import json
import re
import types
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from conftest import cfg_text

from soc.core import config as cfg_mod
from soc.core import consent, doctor, knobs, packs, persona, refusals
from soc.core.providers.rowmap import to_canonical
from soc.core.state import State
from soc.core.writers import Writers

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "soc" / "core"

# ------------------------------------------------------------ 1+2. the scan
# The vocabulary that stopped being the engine's. Note these are *string
# literals in executable code*: half of this repo's English is prose about
# PTT boards and Facebook Pages, and a scan that shouted at prose would be
# switched off within a week.
FB_CONTAINER_GRAMMAR = ("groups/", "page/", "pages/", "profile/",
                        "other/host", "facebook.com", "fb.com",
                        "profile.php", "story_fbid")

# The words the core is not allowed to say about another platform's objects.
# The grammar tokens above catch a container written in Facebook's shape; these
# catch the other half - a sentence written aloud to an outside agent. `留言` is
# on the list because the core's own prompt discipline used to be titled
# 「留言紀律」, which told a PTT writer its deliverable was a comment.
FB_DISPLAY_NOUNS = ("粉絲團", "社團", "貼文", "留言")


# (file, token) -> why it may stay, and which milestone owes it a move. Fill a
# row in only after reading the line: an allowlist without a reason written by
# someone who looked is how a scan becomes wallpaper.
CORE_STRING_ALLOW = {
    # the shared humanizer still recognises Facebook's own link-wrapping tell.
    # It is a *detection* check, not a container question, so it survived ③;
    # M2 moves the platform-specific tells into the pack and leaves the shared
    # humanizer with the generic ones.
    ("shared/humanizer/validate.py", "facebook.com"):
        "FB link-wrap tell in the shared humanizer; M2 hands platform-specific "
        "validators to the pack",
    # `fb2` help text: the verbs and their wording are the facebook pack's
    # presentation, which M2 (and the dialect half of M0.2) moves out of core.
    # A help string that shows an example key is teaching, not deciding — but
    # it is still one platform's vocabulary sitting in shared code.
    ("verbs_data.py", "groups/"): "fb2 help/example text; pack presentation "
                                  "arrives in M2",
    ("verbs_setup.py", "page/"): "fb2 `scope add` help text; pack presentation "
                                 "arrives in M2",
}

# Core files that may import a platform module. Each row is a debt with a name,
# not a surprise: read the line before adding one. A row that stops matching a
# real import is deleted by `test_the_import_allowlist_is_still_earning_its_
# place` - the guard used to only catch imports WITHOUT a row, so a paid debt
# stayed behind as permission for the next import: `doctor.py`'s row survived
# the round that removed the import it described, and the suite stayed green.
CORE_IMPORT_ALLOW = {}   # M2: empty — no core module imports a platform


def _code_strings(path):
    """(lineno, value) for every string literal that is executable code.

    Docstrings are skipped on purpose: this project explains its decisions in
    prose that names the platforms it is about, and a scan that punished clear
    writing would be silenced. Comments are already invisible to `ast`.
    """
    src = io.open(path, encoding="utf-8").read()
    tree = ast.parse(src)
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            if ast.get_docstring(node, clean=False) is not None:
                first = node.body[0]
                docs.add((first.lineno, first.col_offset))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if (node.lineno, node.col_offset) in docs:
                continue
            out.append((node.lineno, node.value))
    return out


def test_core_no_longer_owns_a_container_vocabulary():
    offenders, used = [], set()
    for path in sorted(CORE.rglob("*.py")):
        rel = path.relative_to(CORE).as_posix()
        for lineno, val in _code_strings(path):
            for tok in FB_CONTAINER_GRAMMAR + FB_DISPLAY_NOUNS:
                if tok not in val:
                    continue
                why = CORE_STRING_ALLOW.get((rel, tok))
                if why:
                    used.add((rel, tok))
                else:
                    offenders.append(f"{rel}:{lineno} holds {tok!r}: "
                                     f"{val[:70]!r} — if it belongs there, list "
                                     f"it in CORE_STRING_ALLOW with the "
                                     f"milestone that owes it a move")
    assert not offenders, (
        "the core is supposed to have no platform vocabulary of its own since "
        "M0.2 ③; it reads the pack's. Offenders:\n" + "\n".join(offenders))
    # an allowlist row whose line has moved (or whose debt got paid) must not
    # stay behind as a comfortable lie: every row has to be load-bearing
    stale = sorted(set(CORE_STRING_ALLOW) - used)
    assert not stale, (
        "these CORE_STRING_ALLOW rows no longer match any code in the core — "
        "either the debt is paid (delete the row) or the file moved (re-earn it "
        "by reading the new line): " + ", ".join(str(s) for s in stale))


def _platform_imports(path):
    """Every (lineno, module) in `path` that reaches into a platform pack.

    Shared by the two assertions below, which have to agree: one says an
    unlisted import is not allowed, the other says a listed import must still be
    there. Written once on purpose - if they walked the tree differently, a
    rename could satisfy one while silently stale-listing the other.
    """
    tree = ast.parse(io.open(path, encoding="utf-8").read())
    out = []
    for node in ast.walk(tree):
        mods = []
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods = [node.module] + [f"{node.module}.{a.name}"
                                    for a in node.names]
        for mod in mods:
            if mod.startswith("soc.platforms.facebook") or \
                    mod.startswith("soc.platforms.mastodon"):
                out.append((getattr(node, "lineno", 0), mod))
    return out


def test_core_does_not_import_a_platform_module():
    offenders = []
    for path in sorted(CORE.rglob("*.py")):
        rel = path.name
        for lineno, mod in _platform_imports(path):
            if rel not in CORE_IMPORT_ALLOW:
                offenders.append(f"{rel}:{lineno} imports {mod}")
    assert not offenders, (
        "a platform module imported by the core means a second platform needs "
        "an engine edit. Every allowed import is named in CORE_IMPORT_ALLOW "
        "with the milestone that owes it a move; offenders: "
        + "; ".join(offenders))


def test_the_import_allowlist_is_still_earning_its_place():
    """A permission nobody is using is a hazard, not a note.

    The check above catches an import with no row; this one catches a row with
    no import. `doctor.py` is the reason it exists: its row said M2 would
    replace the selector check with a pack-contributed one, M2 did exactly that,
    and the row stayed behind - because the guard only looked in one direction,
    the suite stayed green, and the next person to import a platform module into
    `doctor.py` would have been waved through by a debt that was already paid.
    """
    unused = []
    for rel in sorted(CORE_IMPORT_ALLOW):
        found = False
        for path in sorted(CORE.rglob(rel)):
            if _platform_imports(path):
                found = True
        if not found:
            unused.append(rel)
    assert not unused, (
        "these CORE_IMPORT_ALLOW rows no longer match any import in the core - "
        "either the debt is paid (delete the row and say which milestone paid "
        "it) or the file moved (re-earn the row by reading the new line): "
        + ", ".join(unused))


# -------------------------------------------------------------- 3+4. the law
class _NoGrammar:
    id, display_name = "nograme", "a pack with no grammar"


class _Liar:
    id, display_name = "liar", "calls itself something else"

    @staticmethod
    def container_key(raw): return str(raw or "")

    @staticmethod
    def container_prefixes(): return ()      # empty: the guard could not tell

    @staticmethod
    def classify_container(key): return {"kind": "thing",
                                         "addressable": bool(key)}


class _Inventor:
    id, display_name = "inventor", "invents a container out of nothing"

    @staticmethod
    def container_key(raw): return str(raw or "somewhere/")

    @staticmethod
    def container_prefixes(): return ("somewhere/",)

    @staticmethod
    def classify_container(key): return {"kind": "thing",
                                         "addressable": bool(key)}


class _Drifter:
    id, display_name = "drifter", "re-mangles its own keys"

    @staticmethod
    def container_key(raw):
        s = str(raw or "").strip()
        if not s:
            return ""
        return f"thing/{s}" if not s.startswith("thing/") else s[6:]

    @staticmethod
    def container_prefixes(): return ("thing/",)

    @staticmethod
    def classify_container(key): return {"kind": "thing",
                                         "addressable": bool(key)}


def _refuses(manifest, phrase, as_id=None):
    """Register a pack under an id, then demand that loading it fails by name.

    `as_id` is separate because one of the failures is a manifest whose own
    `id` disagrees with the registry row — registering it under its own name
    would hide the very bug being checked.
    """
    pid = as_id or manifest.id
    packs.register(pid, manifest, replace=True)
    try:
        with pytest.raises(packs.PackError) as e:
            packs.resolve(pid)
        assert phrase in str(e.value), str(e.value)
    finally:
        packs.unregister(pid)


def test_a_pack_that_cannot_answer_the_container_questions_is_refused_at_load():
    _refuses(_NoGrammar, "must provide container_key")
    _refuses(_Liar, "non-empty prefixes")          # the guard could not tell a
    #                                            key from a target
    _refuses(_Inventor, "container_key('')")       # "" must stay ""
    _refuses(_Drifter, "idempotent")               # its own key, re-parsed
    # a manifest that renames itself: `status` and `[platform] id` would
    # disagree about which site a deployment is on, and the send would go out
    # under a display name nobody chose
    liar = type("L", (), {"id": "someone-else", "display_name": "x",
                          "container_key": staticmethod(lambda raw: ""),
                          "container_prefixes": staticmethod(
                              lambda: ("a/",)),
                          "classify_container": staticmethod(
                              lambda key: {"kind": "a",
                                           "addressable": bool(key)})})()
    _refuses(liar, "have to agree", as_id="pretender")


def test_an_unknown_platform_is_an_error_that_names_the_alternatives(live):
    try:
        packs.resolve("facebok")
        raise AssertionError("an unknown platform must not resolve")
    except packs.PackError as e:
        assert "facebook" in str(e) and "[platform] id" in str(e), str(e)
    # the CLI says the same thing at set time, before a person's edit can make
    # every container key in their scope table stop matching
    bad = live("config", "set", "platform.id", "facebok", json=True)
    assert bad.rc != 0, bad
    text = (bad.out or "") + (bad.err or "")
    assert "facebook" in text and "fake" in text, text
    # and a stale value that is ALREADY written down is a config problem, so
    # `doctor` and `status` both see it instead of the tool just going quiet
    (live.home / "local.toml").write_text('[platform]\nid = "nosuchpack"\n',
                                          encoding="utf-8")
    r = live("status", json=True)
    assert r.rc in (0, 1), r
    problems = json.dumps(r.json["config_problems"], ensure_ascii=False)
    assert "nosuchpack" in problems, problems
    # a verb that has to read a target must fail by name, not with a stack
    # trace: `status` stays readable precisely because the broken selection is
    # a finding rather than an exception, and the fix is printed where the
    # operator is looking
    w = live("scope", "add", "https://www.facebook.com/groups/12345")
    assert w.rc == 1, w
    text = (w.out or "") + (w.err or "")
    assert "nosuchpack" in text and "facebook" in text and "fake" in text, text
    assert "Traceback" not in text, \
        "a typo in `[platform] id` must be a sentence an operator can act on, " \
        "not a Python dump: " + text[:300]


# ------------------------------------------------------------- 5. two grammars
def test_the_same_target_under_two_grammars_and_the_collapse_it_prevented():
    fb, fk = packs.resolve("facebook"), packs.resolve("fake")
    article = "https://www.ptt.cc/bbs/Gossiping/M.1700000000.A12.html"
    cases = [
        # (target, what the facebook pack says, what the fixture pack says)
        # a Facebook group URL: this is the one shape fake cannot read, because
        # the fake platform is not a website and refuses to invent a container
        # out of a host — its fixtures carry their own keys, and that refusal is
        # what keeps a mistake visible instead of turning it into a scope row
        ("https://www.facebook.com/groups/1234567890/posts/1016/",
         "groups/1234567890", "other/host:facebook.com"),
        ("groups/1234567890", "groups/1234567890", "groups/1234567890"),
        ("board/gossiping", "page/board", "board/gossiping"),
        ("gossiping", "page/gossiping", "other/gossiping"),
        (article, "other/host:ptt.cc", "other/host:ptt.cc"),
        ("home", "home", "other/home"),
        ("", "", ""),
    ]
    for raw, want_fb, want_fake in cases:
        got_fb, got_fake = fb.container_key(raw), fk.container_key(raw)
        assert got_fb == want_fb, f"facebook reads {raw!r} as {got_fb!r}, " \
                                  f"expected {want_fb!r}"
        assert got_fake == want_fake, f"fake reads {raw!r} as {got_fake!r}, " \
                                      f"expected {want_fake!r}"
        # both packs must be stable on their own answers — the guard and the
        # work orders hand keys back and forth on every pass
        assert fb.container_key(got_fb) == got_fb or got_fb == "", \
            f"facebook is not stable on its own key {got_fb!r}"
        assert fk.container_key(got_fake) == got_fake or got_fake == "", \
            f"fake is not stable on its own key {got_fake!r}"
    # the sentence that explains why ③ exists: a PTT-shaped hint read with
    # Facebook's grammar is not empty, it is confidently a Page called "board"
    assert fb.classify_container(fb.container_key("board/gossiping")) == \
        {"kind": "page", "addressable": True}, "a PTT board read as a Page is " \
        "the failure mode this step removes — and it produced no error"
    assert fk.classify_container("board/gossiping") == \
        {"kind": "board", "addressable": True}, "the work order's " \
        "container_kind comes from the pack's classify, so `board` is what the " \
        "agent should be told it is replying under"
    # the collapse: under Facebook's grammar the whole PTT site is ONE
    # container, which is why a real PTT pack must own the parsing (M1)
    assert fb.container_key("https://www.ptt.cc/bbs/Sisaker/M.2.html") == \
        fb.container_key(article) == "other/host:ptt.cc", "both boards in one " \
        "bucket: the scope guard could not have separated them, and neither " \
        "could the read budget's per-container pacing"


# ------------------------------------------- 6. a foreign pack drives everything
class PttPack:
    """A pack the core has never heard of: PTT's article URL says which board an
    article lives on, so the container is the board and the id is the article
    filename. M4's mastodon skeleton will be this shape, one level removed."""

    id = "ptt"
    display_name = "PTT-like pack (M1 rehearsal, in-process)"

    @staticmethod
    def container_key(raw):
        s = str(raw or "").strip()
        if not s:
            return ""
        if s.startswith(("board/", "other/")):
            return s
        m = re.search(r"/bbs/([^/]+)/", s)
        if m:
            return f"board/{m.group(1).lower()}"
        if "://" in s:
            return f"other/host:{(urlsplit(s).netloc or '?').lower()}"
        return f"board/{s.lower()}"

    @staticmethod
    def container_prefixes():
        return ("board/", "other/")

    @staticmethod
    def classify_container(key):
        k = str(key or "")
        if k.startswith("board/") and len(k) > len("board/"):
            return {"kind": "board", "addressable": True}
        return {"kind": "other", "addressable": False}

    @staticmethod
    def permalink_ids(url):
        m = re.search(r"/bbs/[^/]+/(M\.[0-9A-Za-z._-]+)\.html", str(url or ""))
        return (m.group(1) if m else ""), ""

    @staticmethod
    def container_samples():
        return (("https://www.ptt.cc/bbs/Gossiping/M.1700000000.A12.html",
                 "board/gossiping"),
                ("https://www.ptt.cc/bbs/Sisaker/M.2.html", "board/sisaker"),
                ("board/gossiping", "board/gossiping"),
                ("gossiping", "board/gossiping"),
                ("other/host:ptt.cc", "other/host:ptt.cc"),
                ("https://www.ptt.cc/home", "other/host:www.ptt.cc"),
                ("", ""))


@pytest.fixture
def ptt_pack():
    packs.register("ptt", PttPack(), replace=True)
    yield "ptt"
    packs.unregister("ptt")


def _deploy(tmp_path, name, tables_extra=""):
    """A real deployment in a temp directory, driven by its own config file."""
    home = tmp_path / name
    home.mkdir(parents=True, exist_ok=True)
    conf = home / "config.toml"
    conf.write_text(cfg_text(tables_extra=tables_extra), encoding="utf-8")
    return cfg_mod.load(config=str(conf), state=str(home / "state"))


def test_the_write_vocabulary_is_the_packs_answer_not_a_core_constant():
    """M1-c found that `[write] push = "ptt"` was refused at config load: the
    purpose law knew only Facebook's write names, so publishing on PTT was
    impossible *by law* rather than by omission — and the only sound of it was a
    ValueError during config load, not a diagnostic anyone would have read as a
    deployment problem.

    What is guarded here is that the move changed nothing for fb2: Facebook's own
    pack declares exactly the names the core used to ship, so no deployment gains
    or loses a binding because the list changed address, and a pack that says
    nothing (an unknown `[platform] id`) still cannot make a bad key legal — the
    law stops being one platform's vocabulary without becoming permission. Only
    platform-independent registry facts live here, because the pack registry is
    module state that other tests shuffle (see the note below); the PTT side of
    the same law is proven by a real config load, not by reading a table.

    One thing this does NOT claim: the core's own defaults still apply to every
    platform, so a PTT deployment can also bind `page_comment`. Withdrawing the
    core list per platform is M2's question, and this file states what is true
    now rather than what we would like it to be.
    """
    fb = packs.resolve("facebook").bind_names()
    assert set(fb["write"]) == {"comment", "reply", "post", "react",
                                "page_comment", "group_comment",
                                "reply_comment", "group_post", "page_post"}, fb
    assert packs.bind_names("facebook")["write"] >= set(fb["write"])
    # No PTT asserts here on purpose. An earlier version of this check asked the
    # registry for ptt's names, and it passed in the whole-suite order and failed
    # in a five-file subset — the pack registry is module state that other tests
    # register and unregister, so a check that leans on it is green by luck of
    # ordering, not by construction. That fact is proven where it is actually
    # used: tests/test_ptt_publish.py's send-path check loads a real config
    # containing `[write] push = "ptt"`, and the loader only accepts that key if
    # the pack's declared names are in the union — which is the law obeyed, not a
    # description of a table.
    assert packs.bind_names("no-such-platform") == {}, \
        "a mistyped [platform] id must not make a bad key legal"


def test_a_pack_the_core_has_never_seen_drives_the_scope_machinery(tmp_path,
                                                                   ptt_pack):
    cfg = _deploy(tmp_path, "ptt-deploy", '[platform]\nid = "ptt"\n')
    assert cfg.platform == "ptt" and packs.active_id() == "ptt", \
        "`config load` binds the pack this config names — one config, one " \
        "process, one platform, and nothing downstream has to be told"
    st = State(cfg.paths.db, tz=cfg.tz, platform=cfg.platform)

    # ① scope add: an article URL becomes its board, filed as what it is
    cid, created = st.add_container(
        "https://www.ptt.cc/bbs/Gossiping/M.1700000000.A12.html")
    row = st.container(cid)
    assert row["key"] == "board/gossiping", row
    assert row["kind"] == "board", "the kind the work order carries " \
                                   "(`container_kind`) is derived from the " \
                                   "pack's classify, so the agent is told it is " \
                                   "replying on a board, not under a Page"
    # ② the guard, in a vocabulary it has never heard of
    hub = Writers(cfg, st, store=None, no_send=True)
    ok, key, why = hub.guard(
        "https://www.ptt.cc/bbs/Gossiping/M.999.html")
    assert ok and key == "board/gossiping", f"a different article on an " \
                                            f"allowed board must be allowed: " \
                                            f"{key} {why}"
    ok2, key2, why2 = hub.guard("https://www.ptt.cc/bbs/Sisaker/M.3.html")
    assert not ok2 and key2 == "board/sisaker" and "not in scope" in why2, \
        f"a second board must still be refused — the point of the scope guard " \
        f"is that it now works per board: {key2} {why2}"
    # ③ ingest: the board survives, and the article id comes from the pack's
    #    URL grammar rather than a Facebook-shaped parser in the core
    art = to_canonical(
        {"url": "https://www.ptt.cc/bbs/Gossiping/M.1700000000.A12.html",
         "author": "someone", "text": "hi", "kind": "post"}, tz=cfg.tz,
        pack=packs.resolve("ptt"))
    assert art["container"] == "board/gossiping", art
    assert art["external_id"] == "M.1700000000.A12", art
    # ④ the same row read with the facebook pack is the bug ③ removed, kept here
    #    so nobody re-introduces it and calls the result "works for me"
    fb_row = to_canonical(
        {"url": "https://www.ptt.cc/bbs/Gossiping/M.1700000000.A12.html",
         "author": "someone", "text": "hi", "kind": "post"}, tz=cfg.tz,
        pack=packs.resolve("facebook"))
    assert fb_row["container"] == "other/host:ptt.cc", fb_row
    assert fb_row["external_id"] == "", "Facebook's permalink grammar finds no " \
                                        "id here, so even the dedup key would " \
                                        "have been URL-shaped rather than " \
                                        "article-shaped"


# ------------------------------------- 7. switching platform: warn, and re-ask
def test_switching_platform_under_an_existing_scope_warns_and_reasks_consent(
        live, ptt_pack):
    keys = {c["key"] for c in live.status()["scope"]}
    assert any(k.startswith("groups/") for k in keys), (
        "the harness's deployment scoped Facebook containers; that is the "
        "situation this check is about: keys written in one grammar, a pack "
        "selected afterwards")
    r = live("config", "set", "platform.id", "ptt", json=True)
    assert r.rc == 0, r
    assert r.json["after"] == "ptt", r

    d = live("doctor", json=True)
    # rc is 1 here, and that is part of the finding: the switch put the
    # deployment back into "a person has to re-agree before anything goes out",
    # which is a problem, not a warning. Reading only the rc would hide the more
    # useful line underneath it, so this test reads the checks and the warnings
    # as well.
    assert d.rc == 1, d
    problems = json.dumps(d.json.get("problems") or [], ensure_ascii=False)
    assert "consent" in problems.lower(), \
        "switching platform is a guarded change, so the deployment must be " \
        "refusing to send until somebody re-agrees: " + problems
    checks = {c["name"]: c for c in d.json["checks"]}
    assert checks["platform pack"]["ok"] is True, checks["platform pack"]
    assert "board/" in checks["platform pack"]["detail"], \
        "the check must say which grammar is in force, so the operator is not " \
        "left comparing two screens"
    warns = json.dumps(d.json.get("warnings") or [], ensure_ascii=False)
    assert "can scope" in warns and "does not translate" in warns \
        and "groups/" in warns, \
        f"switching `[platform] id` does not translate existing keys, and " \
        f"doctor must say so rather than let every scope entry go inert: {warns}"
    assert "own state directory" in warns, \
        "the advice has to name the honest fix (two platforms want two state "\
        "directories), not just describe the problem"

    # and the consent gate has to notice, because "which site am I on" changes
    # what a send means, not just how fast it goes
    consent = live.json("status")["consent"]
    assert consent["changed"], (
        "a platform switch is a guarded change; an operator who agreed to "
        "Facebook settings should not be assumed to have agreed to another "
        "platform's")
    shown = live("consent", "show").out
    assert "platform.id" in shown, (
        "the re-agreement has to name the knob that moved, or the person is "
        "being asked to approve an unknown: " + shown[:400])
    assert "GUARDED" in shown, shown[:200]


# --------------------------------------------------- 8. the dial is explainable
def test_the_platform_dial_is_explained_guarded_and_agrees_with_the_registry(
        live):
    out = live("config", "explain", "platform.id").out
    assert "container_key" in out, out
    assert "needs your agreement" in out, \
        "the registry says this knob is guarded; `explain` must say so, or the "\
        "only place an operator learns it is after the change"
    assert "platform.id" in out, out
    # the default a bare install gets must be the default the registry claims:
    # two sources of that truth drifting is how `status` starts lying
    cfg = cfg_mod.load(config=str(live.config), state=str(live.state))
    assert cfg.platform == packs.DEFAULT_ID == "facebook", \
        "the harness's config says nothing about a platform, so this checks " \
        "config.load's default against packs.DEFAULT_ID in one line"
    assert cfg.platform_source == "default", \
        "and that the source is reported honestly: a built-in default must not " \
        "look like a decision somebody made"
    # the same dial, declared out loud, must not be treated as a typo: the file
    # is legal, `config set` accepts it, consent snapshots it — and this list is
    # a fourth one, which is exactly the drift this test exists to catch
    declared = _deploy(live.tmp, "declared-platform",
                       '[platform]\nid = "facebook"\n')
    assert declared.problems() == [], \
        f"a written-down `[platform] id = 'facebook'` must be clean: " \
        f"{declared.problems()}"
    assert declared.platform_source == "config", declared.platform_source
    # the consent hash covers it: `consent` snapshots exactly the guarded knobs
    assert knobs.snapshot(cfg).get("platform.id") == "facebook", \
        "if the platform is not in the snapshot, `explain` promising consent is " \
        "a sentence nobody watches"
    st = live.json("status")["platform"]
    assert st["id"] == "facebook" and st["ok"] and st["source"] == "default", \
        "status must name the platform AND who decided it, so a built-in " \
        "default never looks like an operator's choice"
    assert ("fake" in st["known"] and "facebook" in st["known"] and
            st["known"] == sorted(packs.known())), st
    # M1 registered `ptt` in `[project.entry-points."soc.platforms"]`, so a
    # deployment whose install metadata is refreshed sees it as an alternative
    # and one that runs with nothing installed sees only the built-ins. Either
    # way `status` must print exactly the registry's own list, and this
    # deployment still speaks Facebook.


def test_doctor_reports_the_pack_that_is_in_force_with_its_own_law(live):
    d = live("doctor", json=True)
    assert d.rc == 0, d
    row = [c for c in d.json["checks"] if c["name"] == "platform pack"][0]
    assert row["ok"] is True, row
    assert "container law verified on" in row["detail"], row["detail"]
    assert "fake" in row["detail"], "the alternatives belong in the same place " \
                                    "that names the current one, because the " \
                                    "decision to switch is made here"


# --------------------------------- 9. a doctor row follows the pack, not the core
# `packs.doctor_checks` is the hook M2 was booked for: the core used to ask every
# deployment the same Facebook question. What these two checks pin is the pair -
# the deployment on the platform that owns the question keeps it, and a deployment
# on another platform stops being answered for. The third half is the honest
# failure: a pack may declare the hook badly, and the report must survive it.


def test_a_ptt_deployment_is_not_asked_about_another_platforms_selectors(
        live, ptt_pack, tmp_path):
    fb = live("doctor", json=True)
    assert fb.rc == 0, fb
    fb_names = [c["name"] for c in fb.json["checks"]]
    assert "browser selectors" in fb_names, (
        "the Facebook deployment must keep the row it always had: moving the "
        "decision into the pack is not the same as dropping the question")
    cfg = _deploy(tmp_path, "ptt-doctor", '[platform]\nid = "ptt"\n')
    st = State(cfg.paths.db, tz=cfg.tz, platform=cfg.platform)
    r = doctor.run(cfg, st)
    names = [c["name"] for c in r["checks"]]
    assert "browser selectors" not in names, names
    assert len(names) == len(fb_names) - 1, (names, fb_names)


@pytest.fixture
def odd_pack():
    """A pack that declares `doctor_checks` but cannot answer with it."""
    class _Odd:
        id, display_name = "oddpack", "a pack that declares its doctor row badly"

        @staticmethod
        def container_key(raw):
            return str(raw or "")

        @staticmethod
        def container_prefixes():
            return ("odd/",)

        @staticmethod
        def classify_container(key):
            return {"kind": "odd", "addressable": bool(key)}

        @staticmethod
        def doctor_checks(cfg):
            return "I thought I was returning rows"

    packs.register("oddpack", _Odd(), replace=True)
    yield "oddpack"
    packs.unregister("oddpack")


def test_a_pack_that_declares_the_check_badly_costs_one_row_not_the_report(
        tmp_path, odd_pack, monkeypatch):
    cfg = _deploy(tmp_path, "odd-deploy", '[platform]\nid = "oddpack"\n')
    st = State(cfg.paths.db, tz=cfg.tz, platform=cfg.platform)
    # the point of the whole check: `doctor` is where an operator comes when
    # something is already wrong, so a pack cannot be allowed to take the report
    # down with it
    r = doctor.run(cfg, st)
    rows = [c for c in r["checks"] if c["name"] == "pack doctor checks"]
    assert len(rows) == 1, [c["name"] for c in r["checks"]]
    assert rows[0]["ok"] is False, rows[0]
    assert "oddpack" in rows[0]["detail"], rows[0]
    why = [p for p in r["problems"] if p.startswith("pack doctor checks")]
    assert len(why) == 1, r["problems"]
    assert "list of row dicts" in why[0], why[0]

    # and the shape that actually happens in review: the hook raises
    def boom(cfg):
        raise RuntimeError("the pack reached for a module it does not have")

    monkeypatch.setattr(packs.resolve("oddpack"), "doctor_checks", boom)
    rows = packs.doctor_checks(cfg)
    assert len(rows) == 1 and rows[0]["ok"] is False, rows
    assert "RuntimeError" in rows[0]["problems"][0], rows


# ------------------------------------------- 10. the nouns a prompt says aloud
# Container grammar is the half M0.2 ③ moved; the other half is the sentence the
# engine dictates to an outside agent - "you see a {post} (from {place})", "write
# only the {comment}". Those nouns are platform facts, and while the core owned
# them a PTT deployment was told - in the sentence whose whole job is to say where
# the writer is standing - that its post came from a 粉絲團/社團.


_PROMPT_PERSONA = {
    "name": "檢查者", "archetype": "路過的網友", "personality": "",
    "voice": {}, "stance_map": {}, "goal": "", "taboo": [],
}


class _Boardy:
    """A pack that does name its things - the shape the shipped packs use."""
    id, display_name = "boardy", "Boardy Example Board"

    @staticmethod
    def container_key(raw):
        return str(raw or "")

    @staticmethod
    def container_prefixes():
        return ("boardy/",)

    @staticmethod
    def classify_container(key):
        return {"kind": "board", "addressable": bool(key)}

    @staticmethod
    def nouns():
        return {"place": "看板", "comment": "推文",
                "post": "文章"}


def _prompt_for(pack_id, tmp_path):
    """The prompt's own words, from a deployment that really binds that pack.

    Bound, not merely registered: `nouns()` answers for the pack in force, and
    this file already learned once that leaning on whichever pack another test
    left bound is green by luck of ordering, not by construction.
    """
    cfg = _deploy(tmp_path, f"prompt-{pack_id}",
                  f'[platform]\nid = "{pack_id}"\n')
    assert packs.active_id() == pack_id, packs.active_id()
    return persona.render_gen_prompt(
        _PROMPT_PERSONA, {"kind": "post", "text": "週六要揪團嗎"},
        container=None)


def test_a_prompt_speaks_the_platforms_own_words(live, tmp_path):
    fb = _prompt_for("facebook", tmp_path)
    assert "粉絲團/社團" in fb and "一則貼文" in fb, fb
    # the Facebook deployment loses nothing: moving a fact into the pack is not
    # the same as deleting it, and the sentence an outside agent writes from has
    # to be identical to the one it read before the move
    assert refusals.ladder_hint(3).startswith("只輸出留言"),         refusals.ladder_hint(3)

    packs.register("boardy", _Boardy(), replace=True)
    try:
        got = _prompt_for("boardy", tmp_path)
    finally:
        packs.unregister("boardy")
    assert "看板" in got and "一則文章" in got, got
    assert "粉絲團" not in got and "貼文" not in got, got


class _Plain:
    id, display_name = "pllnoun", "Plain Example Network"

    @staticmethod
    def container_key(raw):
        return str(raw or "")

    @staticmethod
    def container_prefixes():
        return ("pllnoun/",)

    @staticmethod
    def classify_container(key):
        return {"kind": "thing", "addressable": bool(key)}


class _Sour(_Plain):
    id, display_name = "sournoun", "Sour Example Network"

    @staticmethod
    def nouns():
        raise RuntimeError("the noun table lives behind a bug")


def test_a_pack_that_declares_no_nouns_borrows_nobody_elses(tmp_path):
    """The fallback must be generic, not the default platform's.

    A third-party pack that stays silent should not be rewarded with Facebook's
    vocabulary - that inheritance IS the bug the hook exists to remove. And a
    hook that raises has to degrade the same way: a wrong noun is embarrassing,
    an unbuildable prompt is a failed round, and `ladder_hint`/`render_gen_prompt`
    are called on paths that already handle a refusal, not a crash.
    """
    for cls in (_Plain, _Sour):
        packs.register(cls.id, cls(), replace=True)
        try:
            cfg = _deploy(tmp_path, f"plain-{cls.id}",
                          f'[platform]\nid = "{cls.id}"\n')
            assert packs.active_id() == cls.id, packs.active_id()
            got = packs.nouns()
            assert got["comment"] == "發言" and got["post"] == "發文", got
            assert got["place"] == cls.display_name, got
            assert got["send_past"] == "sent", got
            assert got["send_gerund"] == "sending", got
            text = persona.render_gen_prompt(
                _PROMPT_PERSONA, {"kind": "post", "text": "週六要揪團嗎"},
                container=None)
            assert "粉絲團" not in text and "貼文" not in text, (cls.id, text)
            assert cls.display_name in text, (cls.id, text[:200])
        finally:
            packs.unregister(cls.id)


def test_facebook_rehearsal_still_says_clicked(live, tmp_path):
    """The shipped voice loses nothing when the verb moves into the pack."""
    cfg = _deploy(tmp_path, "fbverb")
    st = State(cfg.paths.db, tz=cfg.tz, platform=cfg.platform)
    why = consent.state_of(cfg, st)["why"]
    assert "clicked" in why and "pushed" not in why, why
    said = doctor._setup_report(["consent: no consent on record"])[0]["why"]
    assert "clicked" in said and "pushed" not in said, said


# ------------------------------------------------------- verbs a pack runs (M2)
def test_the_facebook_pack_offers_the_verbs_it_runs(live, tmp_path):
    """`login` and `x-probe` are the pack's, not the core's."""
    _deploy(tmp_path, "fbverbs", '[platform]\nid = "facebook"\n')
    assert set(packs.tool_verbs()) == {"login", "x-probe"}, packs.tool_verbs()
    assert all(callable(v) for v in packs.tool_verbs().values())


def test_a_deployment_on_another_platform_is_not_driven_through_facebook(
        live, ptt_pack, tmp_path, capsys):
    """Measured before this seam: a PTT deployment typing `fb2 login` opened a
    Chromium window on facebook.com. It now says it has no such verb."""
    _deploy(tmp_path, "pttverbs", '[platform]\nid = "ptt"\n')
    assert packs.tool_verbs() == {}, packs.tool_verbs()
    from soc.core import verbs_setup

    ns = types.SimpleNamespace(headless=True, url="", out=None, json=False)
    try:
        verbs_setup._pack_verb("login", None, ns)
        raise AssertionError("die() should have exited")
    except SystemExit as e:
        assert e.code == 1, e.code          # the fb voice reads USAGE as 1
    got = capsys.readouterr()
    said = (got.out + got.err)
    assert "pack: ptt" in said, said
    assert "facebook.com" not in said and "Chromium" not in said, said


def test_the_remedy_words_live_in_the_pack_not_the_core():
    """The locator report tells a person which document explains what the site
    was showing. That document is a platform's, so the sentence is the pack's.

    Scope note, written because my first draft of this test was too wide: it
    also banned `selectors.toml` from the core, and failed on `paths.py`,
    `doctor.py`, `observe.py`. Those three name the *path* to a deployment's
    locator file - a plumbing fact `status` and `doctor` have to report for any
    platform that has one - whereas the remedy sentence names a *document* and
    explains what to read. Paths are the core's; advice about a platform's own
    documentation is the pack's.
    """
    core = [p.name for p in sorted(CORE.glob("*.py"))
            if "checkpoint_decoder" in p.read_text(encoding="utf-8")]
    assert core == [], core
    pack = (Path(__file__).resolve().parents[1] / "soc" / "platforms"
            / "facebook" / "__init__.py")
    assert "checkpoint_decoder" in pack.read_text(encoding="utf-8")


def test_a_pack_that_declares_its_verbs_badly_offers_none(live, monkeypatch):
    """A hook that raises, or answers junk, must cost the verb and not the
    round - and must not fall back to another platform's browser."""
    monkeypatch.setattr(packs.active(), "tool_verbs",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")),
                        raising=False)
    assert packs.tool_verbs() == {}
    monkeypatch.setattr(packs.active(), "tool_verbs", lambda: ["login"],
                        raising=False)
    assert packs.tool_verbs() == {}


# ---------------------------------- what a core sentence tells you to type (M2)
_INSTRUCTION = re.compile(r"\bfb2 [a-z]")

# Files whose sentences about what to type now carry the placeholder. The list
# is a promise, not a description: a file on it may not go back to quoting
# fb2's name, and a file not on it has to say why it still does.
PROG_CLEAN = ("cli.py", "consent.py", "doctor.py", "observe.py", "persona.py",
              "step.py")

# The remaining debt: measured, file by file, with the reason each is tolerated
# and the count it is allowed at. Checked both ways — silence is not permission
# (M2's first knife learned that a paid-off row becomes a licence for the next
# violation), and a file may neither grow past its number nor quietly join the
# list. `paths.py` is deliberately absent: it mentions fb2 in prose, which is a
# sentence about the tool, not a thing it tells anybody to type.
PROG_DEBT = {
    "verbs_data.py": (29, "verb help text; argparse prints it, not"
                          " `dialect.show`, so it needs the `prog` argument"),
    "verbs_setup.py": (18, "verb help text, same reason"),
    "flow.py": (22, "work-order prose naming fb2's verbs"),
    "knobs.py": (7, "knob help; the sentences are built where the knob table"
                    " is read"),
    "state.py": (6, "audit and log hints naming fb2's verbs"),
    "writers.py": (4, "binding diagnostics naming fb2's verbs"),
    "notify.py": (2, "digest text naming fb2's verbs"),
    "upkeep.py": (2, "retention hints naming fb2's verbs"),
    "config.py": (2, "config diagnostics naming fb2's verbs"),
    "dialect.py": (2, "prose about the voices themselves; naming fb2 there is"
                      " the subject, not an instruction"),
    "scout.py": (1, "one hint naming fb2's verbs"),
}


def _parser_help_lines(path):
    """Line numbers owned by `build_parser`, when a file defines one.

    argparse writes its own help, so the print-time placeholder never sees it:
    those strings must be built from the `prog` argument instead, which is a
    separate knife (M2 4-b). Excluding them here is a scope statement, and it
    is checked, not assumed.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "build_parser":
            return set(range(node.lineno, (node.end_lineno or 0) + 1))
    return set()


def test_a_clean_file_never_quotes_one_voice_in_what_it_recommends():
    bad = []
    for name in PROG_CLEAN:
        path = CORE / name
        assert path.is_file(), name
        # argparse writes its own help, and those lines are a separate knife
        help_lines = _parser_help_lines(path)
        for lineno, val in _code_strings(path):
            if _INSTRUCTION.search(val) and lineno not in help_lines:
                bad.append((name, lineno, val[:60]))
    assert bad == [], bad


def test_the_files_still_naming_fb2_are_named_and_counted():
    """The ledger is checked both ways: no new file joins it quietly, and no
    row outlives the debt it was written for."""
    got = {}
    for path in sorted(CORE.glob("*.py")):
        if path.name in PROG_CLEAN:
            continue
        help_lines = _parser_help_lines(path)
        hits = [n for n, v in _code_strings(path)
                if _INSTRUCTION.search(v) and n not in help_lines]
        if hits:
            got[path.name] = len(hits)
    assert set(got) == set(PROG_DEBT), (
        "the files that still name fb2 in what they recommend are not the list"
        " that said they would: " + repr(sorted(set(got) ^ set(PROG_DEBT))))
    for name, (n, why) in PROG_DEBT.items():
        assert why, name                          # a row that says nothing
        assert got[name] == n, (                  # debt that grows, or quietly
            f"{name} was registered at {n} sentences naming fb2, now it has "
            f"{got[name]}")                       # shrank without the ledger
                                                 # being told
