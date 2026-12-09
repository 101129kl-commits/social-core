"""A PTT deployment patrols a board through the real command line.

The claim is narrow on purpose, and the narrowness is the thing being tested.
Earlier slices proved the pieces: the offline reader maps PTT rows to events
(M1-b), the writer answers three ways (M1-c), the shipped example loads and
binds what the pack offers (M1-d A1). None of them had ever put those pieces in
front of a scheduled round: `scout` had only ever been exercised at the provider
seam, and a provider that works when a test calls it directly can still do
nothing in a deployment whose scope names a container in a grammar its reader
does not speak.

So this check asks one question — when a PTT deployment patrols, does anything
arrive? — and it deliberately does NOT ask whether anything was sent:

* the writer bound here is `fake`, not `ptt`. That is the whole point of this
  file: it proves the round machinery accepts a platform-specific kind and a
  PTT container. The shipped PTT example (with `[write] push = "ptt"`) is what
  carries the PTT binding, and test_ptt_deployment.py is where that is proven.
* the round runs with `--no-send`, and the check asserts `sync.sent == 0`, so a
  reader of a green test here cannot conclude that a board was ever written to.
  Live write is still deferred (D7: an account and a manual same-IP 2FA).

Two harness facts are load-bearing and are stated rather than assumed:
* `ptt_file` is registered into `providers.BUILTIN` here because this checkout's
  entry-point metadata is stale (a recorded disease), which is also why
  cfg.problems() calls it unknown on the shipped example. On a proper install the
  pack's own manifest gives the same registration, and the monkeypatch below is
  the closest honest stand-in for it, not a shortcut around the law.
* the scope URL has to carry the article id exactly as the row does. An earlier
  probe scoped `M.1700000000.A12.html` while the row's aid is
  `M.1700000000.A12.A0F.html`: the container was added, `containers` showed one
  row, everything looked configured — and the patrol matched nothing, because a
  key from one grammar never matches a target written in another. A container
  that is "almost" right is the failure mode this file exists to catch.
"""
from __future__ import annotations

from pathlib import Path

from conftest import Facebook, cfg_text

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = (ROOT / "tests" / "fixtures" / "ptt_rows.jsonl").as_posix()
ARTICLE = "https://www.ptt.cc/bbs/Gossiping/M.1700000000.A12.A0F.html"

# how the pack's manifest registers the offline reader; stale entry-point
# metadata in this checkout is the recorded reason the harness re-declares it
FILE_SPEC = "soc.platforms.ptt.read.file_import:PttFileReader"


def _deployment(tmp_path, capsys, monkeypatch):
    monkeypatch.setitem(__import__("soc.core.providers", fromlist=["BUILTIN"]
                                    ).BUILTIN["read"], "ptt_file", FILE_SPEC)
    text = cfg_text(tables_extra='[platform]\nid = "ptt"\n',
                    read_feed="ptt_file", read_comments="ptt_file",
                    providers_extra=f'[providers.ptt_file]\n'
                                    f'file = "{FIXTURE}"\n',
                    write_extra='push = "fake"\n',
                    scout_extra="replies = false\n")
    return Facebook(tmp_path, capsys, text)


def test_a_ptt_deployment_patrols_a_board_and_opens_work_orders(tmp_path, capsys,
                                                                monkeypatch):
    f = _deployment(tmp_path, capsys, monkeypatch)
    assert f("init").rc == 0, f("init")
    assert f("persona", "use", "gentle_auntie").rc == 0
    add = f("scope", "add", ARTICLE)
    assert add.rc == 0, add

    # the deployment really is PTT-shaped before anything patrols it. `status`
    # answers through the same envelope as `step` (ok/command/data/meta), so the
    # platform block lives under data — a fact worth writing down because `doctor`
    # keeps its `problems` at the top level instead, which is the verb-envelope
    # inconsistency PLAN-v3 already booked for M2
    st = f("status", json=True)
    assert st.rc == 0, st
    assert st.json["data"]["platform"]["id"] == "ptt", st.json["data"]["platform"]

    # patrol is due on the wall clock, so the deployment's own database says so
    con = f.db()
    con.execute("update containers set next_patrol_at = 0")
    con.commit()

    r = f("step", "--no-send", json=True)
    assert r.rc == 0, r
    d = r.json["data"]
    sc = d["scout"]
    assert sc["errors"] == [], sc["errors"]
    assert not sc.get("skipped"), (
        f"the round skipped patrol instead of running it: {sc.get('skipped')}")

    # the actual claim: a PTT board is read, rows become events, events open jobs
    assert sc["patrolled"], sc
    assert sc["events_new"] >= 1, (
        "the patrol visited the container but read no rows: the reader, the "
        "container grammar and the scoped target have to agree, and when one "
        "of them speaks another platform's grammar the round still reports "
        "success — which is why this line is here")
    assert sc["orders_opened"] >= 1, sc

    # and no Facebook-flavoured complaint survived the round
    bad = [x for x in d["findings"]
           if "unknown provider" in x or "is not a read provider" in x
           or "not a write provider" in x]
    assert not bad, f"the PTT deployment still reads as misconfigured: {bad}"

    # nothing was sent, and the test says so out loud rather than letting a
    # green round be read as a live write
    assert d["dry_run"] is True, d["dry_run_reasons"]
    assert d["sync"]["sent"] == 0, d["sync"]


def test_this_round_does_not_claim_a_ptt_wire(tmp_path, capsys, monkeypatch):
    """A guard against over-reading the check above.

    The writer bound in this deployment is `fake`. If somebody later binds
    `push = "ptt"` here, this file's claim changes from "the round machinery
    accepts a platform-specific kind" to "a PTT board was written", and the
    second claim needs an account, credentials and a same-IP 2FA (D7). Pinning
    the binding here means the claim cannot widen by accident while somebody is
    editing a config line for another reason.
    """
    f = _deployment(tmp_path, capsys, monkeypatch)
    text = f.config.read_text(encoding="utf-8")
    assert 'push = "fake"' in text, text
    assert 'push = "ptt"' not in text, (
        "binding the real PTT writer here makes this file's round claim a live "
        "write, which the deferred D7 has not earned")
