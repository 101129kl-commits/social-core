"""A PTT deployment is a real deployment, not a test fixture wearing a hat.

The repo ships one live config (a Facebook deployment). This file adds a second
kind of claim: that a PTT deployment *loads*, and that its bindings say what the
pack can actually do. Two things are proven separately on purpose:

* **this file** proves the shipped example loads clean and binds things the pack
  declares. It does NOT prove a live board was touched, nor that a whole round
  ran (that claim belongs to the offline round test).
* the example's read bindings are the offline file reader, so a fresh copy of
  this file runs end-to-end without an account. That is a decision, not laziness:
  an example that cannot be run is an example nobody runs.

Every knob under `[ptt]` here must be a knob the pack declares — the example is
allowed to differ from a default, never to invent a key the pack would reject.
"""
from __future__ import annotations

import re
from pathlib import Path

from soc.core import config as config_mod

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "config" / "ptt.example.toml"


def test_the_shipped_ptt_example_loads_and_binds_what_the_pack_offers():
    assert EXAMPLE.is_file(), (
        "a PTT deployment must ship as an example, not only as prose")
    # the loader raises on an unknown key — which is exactly how this example earned
    # its shape: it once carried `[scout] post_kind_list`, the loader rejected it, and
    # the right answer was to delete an invented knob rather than widen the allow-list
    # to fit a guess. So a successful return here IS the clean-load proof; the
    # `config_problems` field belongs to `status --json`, one layer up, and is checked
    # there, not by reaching into Config for an attribute it never had.
    cfg = config_mod.load(str(EXAMPLE), state=str(ROOT / "state" / "probe_ptt_example"))
    assert cfg.platform == "ptt", "the example must be a PTT deployment"

    # offline-first on purpose, so the example can actually be run
    assert cfg.read == {"feed": "ptt_file", "comments": "ptt_file"}, cfg.read

    # exactly the push family is bound here — the unwired kinds are deliberately absent
    assert set(cfg.write) == {"push", "boo", "arrow", "comment"}, cfg.write
    assert set(cfg.write.values()) == {"ptt"}

    # the board the writer will actually push to. `Config` exposes the core tables,
    # not the pack table (there is no cfg.packs — a fifth invented name I chose not to
    # invent a sixth for), so this is checked against the shipped text: what an
    # operator copies is the file, not an object graph.
    m = re.search(r'^boards *= \["([A-Za-z0-9_-]+)"\]',
                  EXAMPLE.read_text(encoding="utf-8"), re.M)
    assert m, "the example must name the board it pushes to"
    assert m.group(1) == "Gossiping", m.group(1)


def test_the_example_invents_nothing_the_pack_would_reject():
    config_mod.load(str(EXAMPLE), state=str(ROOT / "state" / "probe_ptt_example2"))
    text = EXAMPLE.read_text(encoding="utf-8")
    # "does the example invent a [ptt] key?" needs no hand-kept list to answer: the
    # loader validates pack tables and raises on an unknown key — proven the hard way
    # when this file carried an `[scout] post_kind_list` that nothing in the core
    # declares or consumes. The load above returning at all IS that proof, and a
    # second allow-list here would only add a second place that can drift.
    #
    # What the pack's knobs() table IS good for is naming a two-tier distinction I
    # nearly fused into one: Pack.knobs() declares the typed, validated knobs (byte
    # budgets, gaps, caps, require_read_back, ...), while ppt_id / ppt_pw / boards /
    # read_post_kind / post_kind_list are the pack's identity-and-board fields, a
    # different table. An earlier draft of this check demanded every [ptt] key of the
    # example appear in knobs() — that would have been wrong *about the pack*, not
    # about the example, so it is replaced here rather than widened.
    from soc.platforms import ptt as ptt_pack

    declared = set(ptt_pack.Pack.knobs().get("ptt") or {})
    assert {"max_push_bytes", "min_push_gap_s", "require_read_back"} <= declared, (
        "the pack's validated-knob table lost knobs the writer depends on: "
        f"{sorted(declared)}")
    assert not ({"ppt_id", "boards"} & declared), (
        "identity/board fields must not be claimed by knobs() too — "
        "two tables, one key")

    # ...and the example must not quietly bind a kind the writer refuses to send
    m2 = re.search(r"^\[write\]\n(.*?)(?=^\[|\Z)", text, re.M | re.S)
    assert m2, "the example must carry a [write] section"
    bound = set(re.findall(r"^([a-z0-9_]+) *=", m2.group(1), re.M))
    # the writer's own tables, read by importing them instead of pattern-matching a
    # guessed source shape (my regex asked for a `_KIND_METHOD[...]` table that never
    # existed — a seventh invented name — so this now asks the module directly, and it
    # cannot drift when the source is reworded)
    from soc.platforms.ptt.providers import publish as publish_mod

    implemented = set(publish_mod.KIND_TO_COMMENT_TYPE)
    refused = set(publish_mod.NOT_YET)
    assert implemented, "the writer must name the kinds it implements"
    assert not (implemented & refused), (
        f"a kind cannot be both implemented and refused: "
        f"{sorted(implemented & refused)}")
    assert bound == implemented, (
        "the example binds exactly the kinds the writer implements — binding a "
        f"refused kind would make the example lie: {sorted(bound ^ implemented)}")

    # ...and every bound purpose must be one the pack offers at all. That is the law
    # that made PTT publishing impossible before `bind_names` existed, so it is
    # checked from the pack class rather than from the shared registry, which other
    # tests overwrite with a synthetic pack.
    offered = set(ptt_pack.Pack.bind_names()["write"])
    missing = sorted(bound - offered)
    assert not missing, (
        f"the example binds purposes the pack does not declare: {missing}")
