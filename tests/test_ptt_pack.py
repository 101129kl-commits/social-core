"""M1 — a PTT pack the core has never met, checked offline.

This is the milestone's whole argument in one file: PTT's board names, its
Big5-byte physics, its push interval, its own knobs and its own pacing classes
all arrive *from the pack*, and every door the core owns — the container law,
`config explain`/`set`/`show`, type validation, the consent snapshot, `doctor`,
`status`, the "is this a legal top-level key" question, and the gate's three
tiers — answers for them without one line of core code knowing the word PTT.
The only core line M1 needed is `"pace_class"` in
`packs.OPTIONAL_CALLABLES` (so the hook is validated at load like the others);
`git diff --stat` at the end of the milestone shows it.

Unlike `tests/test_platform_packs.py`, which rehearses a foreign pack with a
fixture written in that file, every check here runs against the **shipped**
manifest in `soc/platforms/ptt/__init__.py`, registered by the same spec string
the entry point uses (`soc.platforms.ptt:Pack`). Registering the spec rather
than an object is deliberate: it puts ④'s shadowed-hook law to work on the real
pack, so an ability written at module level and left off the manifest stops
this test instead of shipping as a rule nobody reads.

What is **not** here: readers, writers, and anything that logs in. PyPtt 2.3.19
needs an account, and this box has none (`docs/PTT-API.md` §5), so the live
write stays open in `docs/DEFERRED-NEXT-ROUND.md`.
"""

import ast
import json
from pathlib import Path

import pytest
from conftest import Facebook, cfg_text

from soc.core import atoms, config as cfg_mod, gate as gate_mod
from soc.core import knobs, packs
from soc.core.knobs import BOOL, INT, MAP, SECONDS
from soc.core.rules import Ctx

REPO = Path(__file__).resolve().parents[1]
CORE = REPO / "soc" / "core"
SPEC = "soc.platforms.ptt:Pack"
ARTICLE = "https://www.ptt.cc/bbs/Gossiping/M.1700000000.A12.html"

# The dials the pack ships, spelled once.
PTT_KEYS = ("min_push_gap_s", "min_post_gap_s", "max_push_bytes",
            "max_title_bytes", "require_board_prefix", "require_read_back",
            "send_caps")
GUARDED = ("min_push_gap_s", "min_post_gap_s", "max_push_bytes",
           "require_read_back")
UNGUARDED = ("max_title_bytes", "require_board_prefix", "send_caps")
# `send_caps` is left out of the core scan on purpose: the core owns a key of
# that name already (`[limits] send_caps`, M0.2 ①), and a scan that flagged the
# core's own spelling of it would be a scan somebody switches off.
PTT_TOKENS = PTT_KEYS[:-1]

PTT_TABLES = '[platform]\nid = "ptt"\n'
FB_GROUP = "https://www.facebook.com/groups/1234567890/posts/1016/"


@pytest.fixture
def ptt_pack():
    """The shipped manifest, resolved the way the registry resolves it."""
    packs.register("ptt", SPEC, replace=True)
    manifest = packs.resolve("ptt")
    yield manifest
    packs.unregister("ptt")


def _deploy(tmp_path, capsys, tables_extra=PTT_TABLES):
    """A real `facebook`-shaped deployment whose `[platform] id` is PTT."""
    return Facebook(tmp_path, capsys, cfg_text(tables_extra=tables_extra))


def _payload(res):
    """⑤: on a PTT deployment the answer comes in PTT's envelope.

    Left unwrapped in the assertions rather than overridden to `facebook`: which
    accent a PTT deployment really speaks, and whether the verbs still answer
    in it, is part of what this pack has to keep true.
    """
    body = res.json
    if isinstance(body, dict):
        return body.get("data", body)
    return body


def _ctx(text, kind="", extra=None, event=None, container=None):
    """The ctx a round would hand the gate, built by hand.

    Built from the gate's own `Ctx` rather than a duck-typed stand-in, so a
    field the atoms start needing shows up as a failure here instead of as an
    atom that quietly stopped measuring something.
    """
    ctx = Ctx(event=event or {}, draft_text=text, container=container,
              notable_status="", sensitive_hits=[], first_seen_author=False,
              words=[], action_kind=kind)
    if extra:
        ctx.extra = {**(getattr(ctx, "extra", None) or {}), **extra}
    return ctx


def _bind_ptt(tmp_path, tables_extra=PTT_TABLES):
    """Bind this process to a PTT deployment (the atoms registry is keyed by
    the *active* pack), and hand back its config."""
    conf = tmp_path / "ptt.toml"
    conf.write_text(cfg_text(tables_extra=tables_extra), encoding="utf-8")
    return cfg_mod.load(config=str(conf), state=str(tmp_path / "state"))


# ------------------------------------------------------------ ③ the container law
def test_the_shipped_pack_loads_under_the_container_law(ptt_pack):
    """The two laws and the samples, run by the registry on the real pack."""
    assert ptt_pack.id == "ptt" and ptt_pack.display_name
    assert ptt_pack.voice == "ptt", \
        "PTT speaks PTT's envelope and its rc ladder, declared by the pack (⑤)"
    assert ptt_pack.container_key("") == ""
    assert ptt_pack.classify_container("") == {"kind": "other",
                                              "addressable": False}
    assert ptt_pack.container_prefixes() == ("board/", "user/", "other/")
    note = packs.law_note("ptt")
    assert "container law verified on" in note and "15 samples" in note, note
    for raw, want in ptt_pack.container_samples():
        got = ptt_pack.container_key(raw)
        assert got == want, f"{raw!r} became {got!r}, expected {want!r}"
        assert ptt_pack.container_key(got) == got, \
            f"{got!r} is not this pack's own fixed point"
    assert ptt_pack.classify_container("board/gossiping") == {
        "kind": "board", "addressable": True}, \
        "a work order is told it is answering on a board, because the pack " \
        "said so and the core only carried the word"
    assert ptt_pack.classify_container("user/wacowoyo") == {
        "kind": "user", "addressable": True}
    assert ptt_pack.permalink_ids(ARTICLE) == ("M.1700000000.A12", ""), \
        "the article id comes out of the pack's URL grammar; PTT has no " \
        "comment id, so the second half is honestly empty"
    assert ptt_pack.permalink_ids("https://www.ptt.cc/bbs/Gossiping/") == \
        ("", ""), "a board page carries no article id"
    assert ptt_pack.container_key("M.1700000000.A12").startswith("other/"), \
        "an article id on its own does not say which board, so it is not a " \
        "container: only `get_post(board, aid=…)` can name both"


def test_a_facebook_target_read_here_is_refused_not_misread(ptt_pack):
    """The two grammars cannot be confused, and the refusal is symmetric.

    ③'s model is `test_the_same_target_under_two_grammars_…`; this is the same
    fact pointed the other way. What makes it a refusal rather than a wrong
    answer is `addressable: False`: `scope add` turns that into a sentence, so
    the whole of Facebook never lands in one scope row named like a board.
    """
    key = ptt_pack.container_key(FB_GROUP)
    assert key == "other/host:facebook.com", key
    assert ptt_pack.classify_container(key) == {"kind": "other",
                                               "addressable": False}, \
        "a foreign site is not a PTT board; the pack refuses to file it as " \
        "one, which is what keeps `scope add` saying no out loud"
    fb_key = ptt_pack.container_key("groups/1234567890")
    assert fb_key == "other/groups/1234567890" and \
        not ptt_pack.classify_container(fb_key)["addressable"], fb_key
    # the same target read with Facebook's grammar: also not addressable, which
    # is the mirror image of the sentence above
    fb = packs.resolve("facebook")
    mirror = fb.container_key(ARTICLE)
    assert mirror == "other/host:ptt.cc" and \
        not fb.classify_container(mirror)["addressable"], mirror
    assert fb.container_key("https://www.ptt.cc/bbs/Sisaker/M.2.html") == \
        fb.container_key(ARTICLE) == "other/host:ptt.cc", \
        "under Facebook's grammar the whole site is one container — the " \
        "collapse ③ removed, and what PTT's own grammar is for"
    # …and here the two boards are two containers, which is the point
    assert ptt_pack.container_key(ARTICLE) == "board/gossiping"
    assert ptt_pack.container_key("https://www.ptt.cc/bbs/Sisaker/M.2.html") \
        == "board/sisaker"
    assert ptt_pack.container_key("Gossiping") == \
        ptt_pack.container_key("gossiping") == "board/gossiping", \
        "an operator types a board name; PTT's own board lookup is " \
        "case-insensitive, so the key is too"
    assert ptt_pack.container_key("/bbs/Gossiping/index2.html") == \
        "board/gossiping", "a paging URL is still the same board"
    assert ptt_pack.container_key("/home/wacowoyo/A.M.1700000000.A12.html") \
        == "user/wacowoyo"
    assert ptt_pack.container_key("https://www.ptt.cc/bbs/allclass/M.1.html") \
        == "other/allclass" and \
        not ptt_pack.classify_container("other/allclass")["addressable"], \
        "the category index is not a board you may scope: the reference repo " \
        "had to denylist `allclass` for the same reason"


def test_switching_platform_to_ptt_files_a_board_not_a_page(tmp_path, capsys,
                                                           ptt_pack):
    """A PTT deployment's scope table, through the real verbs."""
    f = _deploy(tmp_path, capsys)
    add = f("scope", "add", ARTICLE)
    assert add.rc == 0, add
    st = f("status", json=True)
    keys = {c["key"] for c in _payload(st)["scope"]}
    assert keys == {"board/gossiping"}, keys
    row = [c for c in _payload(st)["scope"] if c["key"] == "board/gossiping"][0]
    assert row["url"] == ARTICLE, row
    other = f("scope", "add", "https://www.ptt.cc/bbs/Sisaker/M.3.html")
    assert other.rc == 0, other
    assert {c["key"] for c in _payload(f("status", json=True))["scope"]} == \
        {"board/gossiping", "board/sisaker"}
    refuse = f("scope", "add", FB_GROUP)
    assert refuse.rc != 0, refuse
    text = (refuse.out or "") + (refuse.err or "")
    assert "Traceback" not in text, text[:300]


# --------------------------------------------------------------- ⑥ the dials
def test_the_ptt_dials_answer_at_every_door(ptt_pack):
    """One table, every door — for dials the core has never heard of."""
    table = packs.knob_table("ptt")
    assert list(table) == ["ptt"], \
        "a pack's knobs live in a section named exactly its id: no pack " \
        "dials into another's house or into the core's"
    assert sorted(table["ptt"]) == sorted(PTT_KEYS), sorted(table["ptt"])

    section, key = knobs.find_path("ptt.min_push_gap_s")
    assert (section, key) == ("ptt", "min_push_gap_s")
    assert sorted(knobs.allowed("ptt")) == sorted(PTT_KEYS), knobs.allowed("ptt")
    for name, want in (("min_push_gap_s", SECONDS), ("min_post_gap_s", SECONDS),
                       ("max_push_bytes", INT), ("max_title_bytes", INT),
                       ("require_board_prefix", BOOL),
                       ("require_read_back", BOOL), ("send_caps", MAP)):
        entry = knobs.describe("ptt", name)
        assert entry and entry["type"] == want, entry
        assert entry["default"] == table["ptt"][name]["default"], entry
        assert str(entry["readers"]).startswith("soc/platforms/ptt/"), entry
        assert entry["why"], f"{name}: a dial nobody can reason about"

    gap = knobs.describe("ptt", "min_push_gap_s")
    assert gap["default"] == 30 and gap["unit"] == "seconds", gap
    assert knobs.describe("ptt", "max_push_bytes")["default"] == 42, \
        "42 Big5 bytes is the reference's number, not one the core invented"
    assert knobs.describe("ptt", "max_title_bytes")["default"] == 44
    assert knobs.describe("ptt", "require_board_prefix")["default"] is True
    assert knobs.describe("ptt", "send_caps")["default"]["push"] == 20, \
        "per-kind caps are the pack's data; the core's `[limits.send_caps]` " \
        "keeps the core's kinds"
    for name in GUARDED:
        assert knobs.is_guarded("ptt", name), name
    for name in UNGUARDED:
        assert not knobs.is_guarded("ptt", name), \
            f"{name}: marking every dial guarded trains an operator to grant " \
            "blindly, which is worse than having no gate at all"
    assert not ptt_pack.knobs().get("limits"), \
        "the load-time law already refuses this, and the pack agrees"


def test_the_shipped_dials_are_explainable_settable_and_consented(tmp_path,
                                                                  capsys,
                                                                  ptt_pack):
    """`explain`, `show`, `set`, the consent diff, `doctor` and `status`."""
    f = _deploy(tmp_path, capsys)
    # The consent promise this check carries is "a guarded dial moved **after**
    # the operator agreed": without the agreement first there is no snapshot to
    # diff against, and `consent show` answers "no consent on record" — pending
    # False, dry_run True for the wrong reason, so `pending is True` was never
    # reachable. `f.setup()` is the operator here. Its default scope is three
    # Facebook URLs, which this deployment refuses (③'s refusal working, not a
    # harness bug), so a PTT deployment is set up with PTT's own containers.
    f.setup(scope=("Gossiping", "https://www.ptt.cc/bbs/Sisaker/M.3.html"))
    expl = f("config", "explain", "ptt.min_push_gap_s")
    assert expl.rc == 0, expl
    assert "NoFastComment" in expl.out, (
        "a PTT dial has to say what the site does when it is wrong, or the "
        "person moving it cannot decide")
    # `needs your agreement` is printed for every knob, with yes or no after it
    # — a substring test on the prose fails on a correct answer, so the
    # guarded/unguarded promise is read from the payload the way ④ and ⑥ do it.
    assert _payload(f("config", "explain", "ptt.min_push_gap_s",
                      json=True))["guarded"] is True, expl.out
    big5 = f("config", "explain", "ptt.max_push_bytes").out
    assert "Big5" in big5 and "split" in big5, big5
    assert _payload(f("config", "explain", "ptt.max_push_bytes",
                      json=True))["guarded"] is True, big5
    prefix = f("config", "explain", "ptt.require_board_prefix", json=True)
    assert _payload(prefix)["guarded"] is False, (
        "the board-prefix rule changes what the writer is asked to fix, not "
        "what leaves unattended — ⑥'s reasoning for the fake pack's same dial, "
        "and the reason moving it must not re-ask consent")

    shown = f("config", "show", json=True)
    rows = {r["key"]: r for r in (_payload(shown).get("all") or [])}
    for name in PTT_KEYS:
        row = rows.get(f"ptt.{name}")
        assert row, f"config show does not list ptt.{name}: {sorted(rows)}"
        assert row["from"] == "default", row
    assert str(rows["ptt.min_push_gap_s"]["default"]) == "30", rows

    st = _payload(f("status", json=True))
    assert sorted(st["platform"]["knobs"]) == sorted(PTT_KEYS), st["platform"]
    assert st["platform"]["id"] == "ptt" and st["platform"]["ok"] is True, \
        st["platform"]
    assert st["config_problems"] == [], st["config_problems"]

    moved = f("config", "set", "ptt.min_push_gap_s", "45", json=True)
    assert moved.rc == 0, moved
    got = _payload(moved)
    assert got.get("guarded") is True, got

    cons_res = f("consent", "show", json=True)
    cons = _payload(cons_res)
    assert cons["pending"] is True, cons
    row = next((r for r in cons["changed"] if r["key"] == "ptt.min_push_gap_s"),
               None)
    assert row and (row["before"], row["after"]) == (30, 45), cons
    assert row["why"], "the diff screen has to say what 30 -> 45 would change"
    human = f("consent", "show")
    assert "min_push_gap_s" in human.out and "45" in human.out, human.out

    doc = f("doctor", json=True)
    checks = _payload(doc).get("checks") or []
    pack_row = {c["name"]: c for c in checks}.get("platform pack")
    assert pack_row and pack_row["ok"] is True, pack_row
    assert "board/" in pack_row["detail"] and "ptt" in pack_row["detail"], \
        pack_row["detail"]
    # Where the pack's atoms actually show up in the health report is this row,
    # not a row whose prose says "contributes": that sentence is
    # `packs.atoms_note()`, and `observe` answers it under its own `pack_atoms`
    # key — no `doctor` check prints it. A scan for the word "contributes"
    # therefore matched nothing here and would have been a red about the wrong
    # thing; the promise worth keeping is that the report says how many atoms
    # came from this pack, and names them with their namespace, so a pack can
    # never rename a core check out of existence.
    atoms_row = {c["name"]: c for c in checks}.get("gate atoms")
    assert atoms_row and atoms_row["ok"] is True, atoms_row
    assert "from pack ptt" in atoms_row["detail"], atoms_row["detail"]
    assert "ptt." in atoms_row["detail"], (
        "the pack's atoms are not namespaced in the report an operator reads "
        "before granting consent: " + atoms_row["detail"][:200])
    # The brake has to release when the operator agrees to the new numbers. This
    # grant is a *re*-agreement — setup() already created the baseline, so without
    # this step the check would only ever have seen `pending: True` and could not
    # tell a deployment that released from one stuck in dry-run forever. Verified
    # out-of-band first: on a PTT deployment `config set ptt.min_push_gap_s 45`
    # makes `consent show` report `changed = [[ptt.min_push_gap_s, 30, 45.0,
    # guarded]], pending True, dry_run True`, and `consent grant` after that makes
    # both go back to False.
    granted = f("consent", "grant", "--note",
                "re-armed after moving the push gap", json=True)
    assert granted.rc == 0, granted
    assert _payload(f("consent", "show", json=True))["pending"] is False
    assert _payload(f("status", json=True))["dry_run"] is False, (
        "a deployment that re-agreed must stop holding every send hostage; "
        "leaving dry_run on would be the silent wrong direction ⑥ warned about")


def test_a_bad_ptt_value_is_named_and_the_default_still_arrives(tmp_path,
                                                                capsys,
                                                                ptt_pack):
    """`max_push_bytes = "forty"`: a complaint a person can act on, and a
    pack that still gets a number."""
    f = _deploy(tmp_path, capsys, tables_extra=PTT_TABLES +
               '[ptt]\nmax_push_bytes = "forty"\n')
    st = f("status", json=True)
    assert st.rc == 1, st
    problems = _payload(st)["config_problems"]
    assert any("max_push_bytes" in p for p in problems), problems
    assert any("forty" in p for p in problems), \
        "name the value, not only the key: a person fixing a file reads lines"
    cfg = cfg_mod.load(config=str(f.config), state=str(f.state))
    vals = packs.knob_values("ptt", cfg=cfg)
    assert vals["max_push_bytes"] == 42, \
        "the pack's own default, not an unusable string handed to the site"
    assert vals["_problems"], "the refusal travels with the value"
    fixed = f("config", "set", "ptt.max_push_bytes", "40", json=True)
    assert fixed.rc == 0, fixed
    assert _payload(f("status", json=True))["config_problems"] == []


def test_the_guarded_dials_are_in_the_consent_snapshot_only_where_the_pack_said_so(
        tmp_path, ptt_pack):
    cfg = _bind_ptt(tmp_path, PTT_TABLES + "[ptt]\nmin_push_gap_s = 45\n")
    try:
        rows = {(s, k) for s, k in knobs.guarded_keys()}
        assert {"ptt"} == {s for s, _ in rows if s == "ptt"}
        for name in GUARDED:
            assert ("ptt", name) in rows, sorted(rows)
        for name in UNGUARDED:
            assert ("ptt", name) not in rows, sorted(rows)
        snap = knobs.snapshot(cfg)
        assert snap.get("ptt.min_push_gap_s") == 45, snap
        assert snap.get("ptt.max_push_bytes") == 42, snap
        for name in UNGUARDED:
            assert f"ptt.{name}" not in snap, snap
    finally:
        cfg_mod.load()


def test_a_ptt_section_on_a_facebook_deployment_is_valid_but_inactive(
        tmp_path, capsys, ptt_pack):
    """`[ptt]` written where the deployment is Facebook: not a typo, and not
    installed either."""
    f = Facebook(tmp_path, capsys, cfg_text(
        tables_extra='[ptt]\nmin_push_gap_s = 45\n'))
    f.setup()
    problems = f("status", json=True).json["config_problems"]
    assert not any("top-level" in p and "ptt" in p for p in problems), problems
    assert any("ptt" in p and "do nothing here" in p for p in problems), \
        problems
    assert knobs.allowed("ptt"), \
        "the key is documented and settable, so `explain` still answers for it"


# ------------------------------------------------------------- ④ the physics
def test_the_text_limits_are_big5_bytes_and_become_namespaced_block_atoms(
        tmp_path, ptt_pack):
    cfg = _bind_ptt(tmp_path)
    try:
        assert atoms.active_pack_id() == "ptt", atoms.active_pack_id()
        report = atoms.limits_report()
        assert sorted(report) == ["comment", "default", "push"], report
        for key in ("comment", "push"):
            assert report[key]["max_bytes"] == 42, report[key]
            assert report[key]["encoding"] == "big5", report[key]
            assert report[key]["measurable_here"] is True, \
                "Big5 has to be measurable *here*, or `block` is a story"
            assert report[key]["bytes_per_chinese_char"] == 2, report[key]
        assert report["default"]["max_bytes"] == 20000, report["default"]

        rows = [a for a in atoms.described() if a["owner"] == "pack:ptt"]
        ids = {a["id"] for a in rows}
        assert {"ptt.over_push_limit", "ptt.over_comment_limit",
                "ptt.over_default_limit", "ptt.big5_unencodable",
                "ptt.title_big5_over_limit", "ptt.board_prefix_missing",
                "ptt.push_gap_too_soon"} <= ids, sorted(ids)
        assert all(a["id"].startswith("ptt.") for a in rows), \
            "a pack can never rename a core check out of existence"
        tiers = {a["id"]: a["tier"] for a in rows}
        assert tiers["ptt.over_push_limit"] == "block"
        assert tiers["ptt.push_gap_too_soon"] == "hold", tiers
        bad, warns = atoms.problems(cfg)
        assert bad == [], bad
        assert not any("codec" in w for w in warns), warns

        # 25 Chinese characters = 50 Big5 bytes against a 42-byte push line.
        # `push_gap_age_s` is in the ctx so the pack's own gap atom can answer
        # instead of reporting that it could not measure (see the next test).
        text = "週六見面記得帶水果來喔謝謝大家還有記得要帶冰的回來"
        measured = {"push_gap_age_s": 60}
        _h, blocks, cant = atoms.pack_findings(
            _ctx(text, kind="push", extra=dict(measured)))
        assert cant == [], cant
        assert [b["atom"] for b in blocks] == ["ptt.over_push_limit"], blocks
        fix = blocks[0]["fix"]
        assert "50 big5 bytes" in fix and "42" in fix, fix
        assert "4 Chinese characters in big5" in fix, \
            "the fix line speaks in the unit a person trimming Chinese holds"
        assert "trim at least 8 bytes" in fix, fix

        _h, blocks2, _c = atoms.pack_findings(
            _ctx(text, kind="comment", extra=dict(measured)))
        assert [b["atom"] for b in blocks2] == ["ptt.over_comment_limit"], \
            "the core's own spelling of the act is covered too, so the limit " \
            "is not dead until a writer happens to map one name onto the other"
        assert "42" in blocks2[0]["fix"], blocks2[0]

        _h, blocks3, _c3 = atoms.pack_findings(_ctx("甲" * 12000,
                                                    kind="money"))
        assert [b["atom"] for b in blocks3] == ["ptt.over_default_limit"], \
            "the `default` row measures an act this pack never listed"

        # an emoji: Big5 has no such character, so the site would store garbage
        _h, blocks4, _c4 = atoms.pack_findings(
            _ctx("週六見喔 😀 記得帶水果", kind="push", extra=dict(measured)))
        assert "ptt.big5_unencodable" in [b["atom"] for b in blocks4], blocks4
        assert "😀" in blocks4[0]["fix"], blocks4[0]["fix"]
    finally:
        cfg_mod.load()


def test_a_ptt_check_that_cannot_be_measured_here_is_a_hold(tmp_path, ptt_pack):
    """The board's category list, a title, and the last push time: all three
    need a login or the writer's own record, so the honest answer is `hold`."""
    cfg = _bind_ptt(tmp_path)
    try:
        _h, blocks, cant = atoms.pack_findings(
            _ctx("週六見", kind="post", extra={}))
        assert blocks == [], \
            "an atom that could not measure must not report a violation, and " \
            "must not report a pass either"
        joined = " ".join(cant)
        assert "no title" in joined, cant
        # a title that *is* there, but a board whose categories nobody read:
        # PyPtt only gets `post_kind_list` from `get_board_info`, which needs a
        # login, so the prefix rule cannot be evaluated offline
        unread = _ctx("週六見", kind="post", extra={"title": "週六見"})
        _h, blocks2, cant2 = atoms.pack_findings(unread)
        assert blocks2 == [], blocks2
        assert any("post_kind_list" in c for c in cant2), cant2
        res = gate_mod.apply_platform(unread, gate_mod.GateResult(gate="tier"),
                                      cfg)
        assert res.gate == "hold", res
        assert any("could not run" in r for r in res.reasons), res.reasons

        # the push interval: nobody has measured when the last push left
        _h, blocks2, cant2 = atoms.pack_findings(_ctx("週六見", kind="push"))
        assert blocks2 == [], blocks2
        assert any("push_gap_too_soon" in c for c in cant2), cant2
        known = _ctx("週六見", kind="push", extra={"push_gap_age_s": 4})
        holds2, blocks3, cant3 = atoms.pack_findings(known)
        assert [a for a, _w in holds2] == ["ptt.push_gap_too_soon"], holds2
        assert cant3 == [] and blocks3 == [], (holds2, blocks3, cant3)
        ok = _ctx("週六見", kind="push", extra={"push_gap_age_s": 31})
        holds3, _b4, cant4 = atoms.pack_findings(ok)
        assert holds3 == [] and cant4 == [], (holds3, cant4)

        # a board whose categories WERE read, and a title that ignores them
        missing = _ctx("沒有類別的標題", kind="post",
                       extra={"title": "沒有類別的標題",
                              "board_rules": {"post_kind_list": ["[問卦]"]}})
        _h, blocks5, cant5 = atoms.pack_findings(missing)
        assert [b["atom"] for b in blocks5] == ["ptt.board_prefix_missing"], \
            (blocks5, cant5)
        assert "[問卦]" in blocks5[0]["fix"], blocks5[0]["fix"]
        prefixed = _ctx("[問卦] 週六見", kind="post",
                        extra={"title": "[問卦] 週六見",
                               "board_rules": {"post_kind_list": ["[問卦]"]}})
        _h, blocks6, cant6 = atoms.pack_findings(prefixed)
        assert [b["atom"] for b in blocks6] == [], (blocks6, cant6)

        # 45 Big5 bytes of title: over the 44 PyPtt enforces itself
        long_title = "問" * 23            # 46 bytes
        over = _ctx("body", kind="post",
                    extra={"title": long_title,
                           "board_rules": {"post_kind_list": ["[問卦]"]}})
        _h, blocks7, cant7 = atoms.pack_findings(over)
        assert "ptt.title_big5_over_limit" in [b["atom"] for b in blocks7], \
            (blocks7, cant7)
        assert "46 big5 bytes" in [b for b in blocks7
                                   if b["atom"] ==
                                   "ptt.title_big5_over_limit"][0]["fix"]

        # the operator switched the prefix rule off: no block, no hold either
        off = _bind_ptt(tmp_path,
                        PTT_TABLES + "[ptt]\nrequire_board_prefix = false\n")
        try:
            _h, blocks8, cant8 = atoms.pack_findings(missing)
            assert blocks8 == [], (blocks8, cant8)
            assert not any("post_kind_list" in c for c in cant8), cant8
            title_ok = atoms.pack_findings(_ctx("body", kind="post",
                                                extra={"title": "x"}))
            assert title_ok[1] == [] and title_ok[2] == [], title_ok
        finally:
            cfg_mod.load(config=str(off.paths.config),
                         state=str(off.paths.state))
    finally:
        cfg_mod.load()


# --------------------------------------------------------------- the pacing
def test_pace_class_covers_every_kind_and_holds_the_irreversible_ones(
        ptt_pack):
    """Every act the pack declares has a class, and the irreversible ones open
    at `hold`. M1-c is what asks the question; the answer is ready now."""
    assert "pace_class" in packs.OPTIONAL_CALLABLES, \
        "the one generic line M1 added to the core, so a manifest that ships " \
        "`pace_class()` non-callable fails at load like every other hook"
    pc = ptt_pack.pace_class()
    kinds = {"push", "boo", "arrow", "comment", "post", "reply", "delete",
             "mail", "money"}
    assert set(pc) == kinds, sorted(pc)
    for kind, row in pc.items():
        assert row["mode"] in ("paced", "min-gap", "immediate"), (kind, row)
        assert row["decision"] in ("tier", "hold", "block"), (kind, row)
        if row["irreversible"]:
            assert row["decision"] == "hold", \
                f"{kind}: a push cannot be edited or deleted by the account " \
                "that sent it, so the gate asks first — that is the tier the " \
                "reference's own contract gives it in every preset"
        assert int(row["gap_s"]) >= 0, (kind, row)
        assert row["gap_knob"] == "" or row["gap_knob"] in PTT_KEYS, (kind, row)
        assert row["evidence"], f"{kind} paces on nobody's numbers"
    for kind in ("push", "boo", "arrow", "delete", "money"):
        assert pc[kind]["irreversible"] is True, kind
    assert "comment" in pc, \
        "the core hands the gate `comment` (providers.base.WRITE_PURPOSE), so " \
        "a caller asking about the act it named must not be told `unknown`"
    assert pc["post"]["mode"] == "immediate", \
        "docs/PLAN-v3.md §測試 5: a 發文 does not ride the lognormal clock"
    assert pc["push"]["mode"] == "min-gap" and pc["push"]["gap_s"] == 30
    knobs_table = packs.knob_table("ptt")["ptt"]
    for row in pc.values():
        if row["gap_knob"]:
            assert row["gap_s"] == knobs_table[row["gap_knob"]]["default"], \
                "the pace table and the dial must not disagree about the same " \
                "number — this repo's standing bug is two lists that drift"


def test_the_pack_manifest_is_one_entry_point_and_the_core_stays_blind(
        tmp_path, capsys, ptt_pack):
    """What the distribution wires up, and what the core is still blind to.

    M1-a registered the pack; M1-b legitimately added a *reader* named `ptt`,
    plus its offline twin `ptt_file`, to `soc.readers`. That is packaging, not
    the core learning a platform: the core reaches either name only through the
    provider registry, exactly as it reaches `browser` or `fake`. Two earlier
    workers argued about whether adding a reader would break this check, and
    both were half right — registering `ptt_file` would not (the clause looked
    for `ptt = ` with a space, and `ptt_file = ` does not match), while
    registering a reader literally named `ptt` does. So the prohibition is now
    stated where the truth is: a registration belongs in `pyproject.toml`, a
    name in the core's executed strings does not.

    M1-c then added the other half, and this check's own previous name
    ("registered as a pack only") became false the moment `ptt` appeared under
    `soc.writers` — a writer is registered now, for the push path only. The name
    was part of the claim, so the name changed rather than the prose being
    quietly amended behind a stale title: what this check owns is that the pack's
    *manifest* stays one entry point and that the core stays blind to PTT's
    physics. Which provider registrations exist, and the rule that the writers
    group carries exactly one PTT entry (claiming more would advertise a kind
    M1-c did not build), belongs to tests/test_ptt_publish.py and is not
    duplicated here — two homes is how one rule ends up with two meanings.
    """
    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    platforms = text.split('[project.entry-points."soc.platforms"]')[1]
    platforms = platforms.split("[project.entry-points")[0]
    assert 'ptt = "soc.platforms.ptt:Pack"' in platforms, platforms
    assert "providers" not in platforms and "reader" not in platforms, (
        "the pack itself is one entry point; readers and writers belong to "
        "their own groups (M1-b added readers, M1-c added the push-path "
        "writer)")
    readers = text.split('[project.entry-points."soc.readers"]')[1][:400]
    assert 'ptt = "soc.platforms.ptt.read.live:PttReader"' in readers, (
        "the live PTT reader must be registered where the distribution says "
        "so — BUILTIN alone would only prove this process was patched")
    assert 'ptt_file = "soc.platforms.ptt.read.' in readers, (
        "the offline reader must be registered too — its own check lives in "
        "tests/test_ptt_ingest.py, which asserts the full spec string")
    writers = text.split('[project.entry-points."soc.writers"]')[1][:400]
    assert 'ptt = "soc.platforms.ptt.write.publish:PttWriter"' in writers, (
        "the push-path writer must be registered where the distribution keeps "
        "its list; the one-entry rule and the unwired kinds are checked in "
        "tests/test_ptt_publish.py")

    assert "ptt" not in packs.BUILTIN, \
        "the built-in table is the core's list of platforms it grew up with"
    assert packs.DEFAULT_ID == "facebook"
    assert "ptt" not in knobs.TABLE and "ptt" not in knobs.CORE_TOP_LEVEL, \
        "the core does not ship an empty home for a section it has not met"
    assert "ptt" in knobs.legal_top_level_sections(), \
        "...but writing `[ptt]` is legal, because the registry asks the packs"

    hits = []
    for path in sorted(CORE.rglob("*.py")):
        if "__pycache__" in str(path):
            continue
        for value in _executed_literals(path):
            for token in PTT_TOKENS:
                if token in value:
                    hits.append((path.name, token))
    assert not hits, \
        f"the core names a PTT dial: {sorted(set(hits))} — the dial belongs " \
        f"in [ptt], owned by the pack that has met the site"

    # the spec the entry point publishes is the spec the pack is testable by,
    # and a third-party pack may not quietly take the name over
    assert packs.known().get("ptt") in (None, SPEC), packs.known()

    f = Facebook(tmp_path, capsys, cfg_text(tables_extra='[platform]\nid = "pttx"\n'))
    bad = f("config", "set", "platform.id", "pttx", json=True)
    assert bad.rc != 0, bad
    st = f("status", json=True)
    assert st.rc in (0, 1), st
    problems = json.dumps(_payload(st).get("config_problems"),
                          ensure_ascii=False)
    assert "pttx" in problems, problems
    refuse = f("scope", "add", "Gossiping")
    assert refuse.rc == 1, refuse
    said = (refuse.out or "") + (refuse.err or "")
    assert "pttx" in said and "facebook" in said and "ptt" in said, said[:300]
    assert "Traceback" not in said, said[:300]


def _executed_literals(path):
    """String constants that run; docstrings excluded.

    Prose in this repository is full of the words it forbids elsewhere, and a
    scan that shouted at prose gets switched off rather than obeyed — the rule
    ③ and ⑥ both landed on, applied to M1's dials.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            first = (node.body[0] if getattr(node, "body", None) else None)
            if isinstance(first, ast.Expr) and \
                    isinstance(first.value, ast.Constant) and \
                    isinstance(first.value.value, str):
                docs.add(id(first.value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and id(node) not in docs:
            yield node.value


def test_the_words_the_pack_hands_the_prompt_are_the_ones_the_guide_uses(
        ptt_pack):
    """A PTT writer must not be told to write a 貼文, or to post into a 粉絲團.

    M2 moved the nouns out of the core (`packs.nouns`) because the persona
    prompt names things out loud - "you see a {post} (from {place})", "output
    only the {comment}" - and while the core owned those words a PTT deployment
    was told, in the sentence whose only job is to say where the writer is
    standing, that its post came from a 粉絲團/社團.

    `place` and `post` are pinned against `config/ptt.example.toml` rather than
    against this file's own opinion: the example is what an operator reads when
    setting a deployment up, so if the guide says 看板/文章 and the pack answers
    with other words, the guide and the prompt end up describing two different
    sites. `comment` is 推文 because that is what the reference skill calls the
    object (its own description reads "reading 推/噓/→ comments"); it is asserted
    here so the table is complete, and end to end in
    `tests/test_platform_packs.py`.
    """
    got = ptt_pack.nouns()
    assert got == {"place": "看板", "comment": "推文", "post": "文章",
                   "send_past": "pushed", "send_gerund": "pushing"}, got
    example = (REPO / "config" / "ptt.example.toml").read_text(encoding="utf-8")
    for slot in ("place", "post"):
        assert got[slot] in example, (
            f"the shipped PTT guide uses a different word for {slot}: pack says "
            f"{got[slot]!r}, the example config does not contain it")


def test_a_dry_run_on_ptt_says_pushed_not_clicked(ptt_pack, tmp_path, capsys):
    """The act itself is a platform fact, like the nouns (D9).

    A PTT deployment sends through an API push; there is no button and no
    browser. Saying "nothing was clicked" in its rehearsal report is the same
    kind of mistake as telling its writer the post came from a 粉絲團: the
    sentence describes a different site, and the operator has to translate it
    back before they can trust the report.
    """
    f = _deploy(tmp_path, capsys)
    assert f("init").rc == 0
    r = f("step")
    assert r.rc == 0, r
    said = r.out + r.err
    assert "nothing was pushed" in said, said
    assert "clicked" not in said, said
    # D9's second half: even the lines `step` prints itself, and argparse's
    # own help, have to speak the voice the operator is listening to.
    assert "%PROG%" not in said and "@PROG@" not in said, said
    assert "ptt answer" in said and "facebook answer" not in said, said
