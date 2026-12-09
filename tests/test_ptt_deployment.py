"""A PTT deployment is a real deployment, not a test fixture wearing a hat.

The repo ships one live config (a Facebook deployment) and this example (a PTT
one). A file an operator copies makes claims different from a fixture's, so the
claims are kept apart on purpose:

* **this file** proves the example loads, and that every setting in it is a
  setting somebody actually reads. It does not prove a live board was touched,
  nor that a whole round ran — that claim belongs to the round test.
* the read bindings are the offline file reader, so a fresh copy runs without an
  account. That is a decision, not laziness: an example nobody can run is an
  example nobody runs.

Writing this example caught three of my own errors, and each is pinned below so
it cannot drift back: a `[persona]` table that does not exist (`[[account]]` is
the real one, and `identity` is a bare top-level key); credentials written under
`[ptt]`, which no provider ever reads (`providers get ctx.opts, never [ptt]` —
see `soc/platforms/ptt/providers/__init__.py`'s own docstring), when the real
home is `secret_env`, whose values are environment-variable NAMES that never
touch this file; and a `[scout] post_kind_list` that nothing in the core declares
or consumes. All three were my notes being wrong, not the shipped docs, and the
loader caught the first and third while the advisory validators caught the second.
"""
from __future__ import annotations

import re
from pathlib import Path

from soc.core import config as config_mod

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "config" / "ptt.example.toml"


def _section(text: str, name: str) -> str:
    """One table's body, bounded by the next table header or end of file, so the
    check is about what an operator copies rather than about whether the author
    remembered a closing tag."""
    m = re.search(rf"^\[{name}\]\n(.*?)(?=^\[|\Z)", text, re.M | re.S)
    assert m, f"the example must carry a [{name}] section"
    return m.group(1)


def test_the_shipped_ptt_example_loads_and_every_setting_it_carries_is_read():
    assert EXAMPLE.is_file(), (
        "a PTT deployment must ship as an example, not only as prose")
    cfg = config_mod.load(str(EXAMPLE),
                          state=str(ROOT / "state" / "probe_ptt_example"))

    # what the example claims to be
    assert cfg.platform == "ptt", "the example must be a PTT deployment"
    assert cfg.identity == "ptt-demo", cfg.identity

    # offline-first on purpose, so the example can actually be run, and the file
    # it points at must exist in the shipped tree, not only in somebody's memory
    assert cfg.read == {"feed": "ptt_file", "comments": "ptt_file"}, cfg.read
    source = ROOT / "tests" / "fixtures" / "ptt_rows.jsonl"
    assert source.is_file(), f"the example reads {source}, which is missing"

    # exactly the push family, all of it to the PTT writer
    assert set(cfg.write) == {"push", "boo", "arrow", "comment"}, cfg.write
    assert set(cfg.write.values()) == {"ptt"}

    # the advisory layer's verdict on the example, stated as two claims rather
    # than one blanket "problems are empty" (which would be false on this box:
    # ptt and ptt_file resolve through entry points, and this checkout's
    # egg-info is stale, so the provider names read as unknown here — a recorded
    # disease, not a defect of the example).
    problems = list(cfg.problems())
    ghosts = sorted(p for p in problems
                    if "unknown key" in p or "does nothing" in p)
    # no ghost at all. The one ghost used to be tolerated here — knobs.py calling
    # push/boo/arrow unknown keys — is gone, because the advisory now unions its
    # vocabulary with packs.bind_names: the same pack answer the load-time law
    # (config.py) already used, and the drift existed precisely because each place
    # kept its own copy of the names. Still written as an equality, now on the
    # empty set, so that losing the pack answer makes this red again instead of
    # quietly excusing a ghost it once allowed.
    assert ghosts == [], (
        f"the advisory reports a ghost key on the PTT example: {ghosts}")
    stray = [p for p in problems if p not in ghosts and "provider" not in p]
    assert not stray, (
        "the example carries a problem nobody can blame on registration: "
        f"{stray}")


def test_the_example_sets_only_keys_the_reader_and_writer_actually_consume():
    text = EXAMPLE.read_text(encoding="utf-8")
    from soc.platforms import ptt as ptt_pack
    from soc.platforms.ptt.read import file_import
    from soc.platforms.ptt.write import publish

    # (a) [ptt] may only carry keys from the pack's validated knob table. This
    # check failed when the example still carried ppt_id/ppt_pw/boards/
    # read_post_kind/post_kind_list: the failure was real, and the fix was to the
    # example, not to the law. Two tables, one key never claimed by both —
    # knobs() declares byte budgets, gaps, caps and switches; board names and
    # article kinds are not operator settings at all (the board comes from the
    # container a scope entry names; article categories come from
    # get_board_info, which needs a login).
    declared = set(ptt_pack.Pack.knobs().get("ptt") or {})
    used = set(re.findall(r"^([a-z0-9_]+) *= ", _section(text, "ptt"), re.M))
    assert used and used <= declared, (
        f"example invents [ptt] keys the pack does not declare: "
        f"{sorted(used - declared)}")
    assert not ({"ppt_id", "ppt_pw", "boards"} & declared), (
        "identity/board fields must not appear in knobs() either — "
        "the two tables stay separate")

    # (b) every [ptt] value here must equal the pack's declared default: an
    # example may show a dial exists, but must not quietly weaken a guard or
    # move a pacing number on the operator's behalf.
    knobs = ptt_pack.Pack.knobs()["ptt"]
    drift = []
    for line in _section(text, "ptt").splitlines():
        m = re.match(r"^([a-z0-9_]+) *= *(.+)$", line.strip())
        if not m or line.startswith("#"):
            continue
        key, got = m.group(1), m.group(2).strip()
        want = str(knobs[key]["default"]).lower()
        if got.lower() != want:
            drift.append(f"{key}: example says {got}, the pack declares {want}")
    assert not drift, "the example drifted a pack default: " + "; ".join(drift)

    # (c) no invented core knob: the loader rejected the one draft had, and the
    # answer was to delete the key rather than widen an allow-list to fit a guess
    assert not re.search(r"^\[scout\]", text, re.M), (
        "the example must not set a [scout] post_kind_list: ScoutCfg has no "
        "such field, it is not in [scout]'s allowed keys, and no reader "
        "consumes it")

    # (d) provider tables: only keys the bound provider accepts. Both providers
    # raise rather than ignore, so a typo'd key is a loud failure at build time
    # — an example carrying one would fail on the operator's first run.
    ptt_file_keys = set(re.findall(r"^([a-z0-9_]+) *=",
                                   _section(text, "providers.ptt_file"), re.M))
    assert ptt_file_keys <= set(file_import.ALLOWED), (
        f"[providers.ptt_file] sets keys the reader rejects: "
        f"{sorted(ptt_file_keys - set(file_import.ALLOWED))}")

    # "ptt" is bound as a writer only. Both halves share one opts table keyed by
    # the provider name, so a key only the writer takes (require_read_back) would
    # be rejected by the reader if the same name were ever bound for reading;
    # the example therefore puts the switch in [ptt] (its canonical home) and
    # leaves the shared table with what both halves accept.
    # the parent table may legitimately be absent: writing NOTHING directly under
    # [providers.ptt] is the correct shape, because both halves of the session
    # share one opts table keyed by the provider name, and the reader would refuse
    # a key only the writer accepts.
    pat = r"^\[providers\.ptt\]\n(.*?)(?=^\[|\Z)"
    m_parent = re.search(pat, text, re.M | re.S)
    body = m_parent.group(1) if m_parent else ""
    writer_keys = set(re.findall(r"^([a-z0-9_]+) *=", body, re.M))
    accepted = set(publish.PttWriter.allowed())
    assert writer_keys <= accepted, (
        f"[providers.ptt] sets keys the writer rejects: "
        f"{sorted(writer_keys - accepted)}")
    assert "require_read_back" not in writer_keys, (
        "the read-back switch belongs in [ptt]; written into the shared opts "
        "table it would be refused by a reader bound under the same name")

    # (e) credentials are environment-variable NAMES, never values: a file that
    # held a password would be a secret in the repo, and the provider says so in
    # its own failure text
    env_block = re.search(r"^\[providers\.ptt\.secret_env\]\n(.*?)(?=^\[|\Z)",
                          text, re.M | re.S)
    assert env_block, "the example must declare secret_env, not inline credentials"
    named = dict(re.findall(r'^([a-z_]+) *= *"([A-Z0-9_]+)"',
                            env_block.group(1), re.M))
    assert set(named) == {"ptt_id", "ptt_pw"}, named
    assert all(v.isupper() for v in named.values()), (
        f"secret_env values must be env var names, not secrets: {named}")
    assert "CHANGE-ME" not in text, (
        "the example must not hand the operator a fake credential to paste in")

    # (f) the bound purposes are exactly what the writer implements, and every
    # one is a purpose the pack offers at all — the law that made PTT publishing
    # impossible before bind_names existed
    implemented = set(publish.KIND_TO_COMMENT_TYPE)
    refused = set(publish.NOT_YET)
    assert implemented and not (implemented & refused)
    bound = set(re.findall(r"^([a-z0-9_]+) *=", _section(text, "write"), re.M))
    assert bound == implemented, (
        f"the example binds a kind the writer refuses to send: "
        f"{sorted(bound ^ implemented)}")
    offered = set(ptt_pack.Pack.bind_names()["write"])
    missing = sorted(bound - offered)
    assert not missing, (
        f"the example binds purposes the pack does not declare: {missing}")
