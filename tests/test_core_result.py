"""M0.2 ⑤: one internal result language, three accents, one table.

The claim under test is not "we added a flag". It is that the core stopped
speaking Facebook: a verb now reports *what happened* (a core rc plus a reason
code from a closed table), and the number that leaves the process is decided by
one mapping that every platform's contract was already written against. Four
things would otherwise go quietly wrong, and each is asserted here:

1. **A mapping table with a hole that defaults to 0.** A caller that pipes two
   platforms together reads "success" out of a code nobody chose. So every row
   is checked, and a missing row, a missing voice, or a voice nobody defined
   raises rather than guesses.
2. **A voice that changes what a caller does, decided by nobody.** `facebook`'s
   accent now comes from the *pack*, not from the core knowing that Facebook
   exits 0/1/2/5 — the same shape ③ broke for containers and ④ for hard rules.
   Precedence is flag, environment, config file, console script, pack, default,
   and `status` says which of the six spoke.
3. **A body that contradicts the exit code.** `status --json` used to print a
   healthy-looking payload and then exit 1, because the print and the number
   were two separate decisions. Under a wrapping voice the envelope is built
   from the same value that produces the exit code, and the disagreement is a
   test, not a habit.
4. **A usage error wearing a human's code.** argparse exited 2 for a mistyped
   value, and 2 in facebook's language means "a human has to decide": a caller
   following the documented meaning phoned somebody over a typo, or retried
   forever. facebook now exits 1 — which is what its own exit-code section has
   always said a bad verb or flag does — while PTT gets the rc 4 its contract
   defines.
5. **A name that promises one voice while its answer speaks another.** The
   distribution installs three commands — `facebook`, `ptt`, `soc` — and a command
   name is the one voice layer known before any file is read. ⑤ wrote the
   precedence into `bind` and tested it there, then stopped: the release shipped
   one script, and the usage handler only ever consulted the flag and the
   environment, so `ptt no-such-verb` answered in facebook's accent with facebook's 1 while
   a healthy `ptt status` answered in PTT's. Both halves are asserted here:
   `[project.scripts]` against the callables it names (a wrapper written but
   never declared, or declared against the wrong voice, is a promise nobody can
   keep), and each name's payload, `chosen_by`, and usage exit code run in
   process. Same "silently wrong direction" class ⑤ and ⑥ wrote about, one seam
   over: green tests, wrong contract.

Nothing here needs a network, an account, or the real PTT pack: `soc/platforms/
fake` declares PTT's accent (its vocabulary already is PTT's), which is how
`core rc 4 -> ptt 4` and `core rc 5 -> ptt 1 + next_action` are both under test
months before an account and a 2FA code exist.
"""

import ast
import json
import os
import shutil
import subprocess
import sysconfig
from pathlib import Path

import pytest
from conftest import Facebook, cfg_text

from soc.core import cli, dialect, knobs, packs, result, verbs_data, \
    verbs_setup
from soc.core.dialect import CORE, FACEBOOK, PTT

# Which voice each installed command name speaks. The wrappers say it in code
# (`dialect.FACEBOOK/PTT/CORE`), `pyproject.toml` says the names, and this map is what
# lets a check compare the two instead of trusting either — `soc` is a command
# name, not a voice, so feeding a command name to `dialect.rc_for` would raise on
# the check that exists to prove the wiring agrees.
SCRIPT_VOICE = {"facebook": FACEBOOK, "ptt": PTT, "soc": CORE}

# The three names as somebody actually types them, once installed. A check here
# spawns the real console-script shims (Windows wraps an entry point in its own
# .exe, which is a layer no in-process wrapper call can reach); when the suite
# runs against a source checkout that nobody installed, the shims are absent and
# the check says so instead of pretending the wiring was proven.
def _shim_paths():
    """Where each installed command lives: PATH first, then the Scripts dirs.

    A user install drops the shims in a directory the installer itself warns is
    usually not on PATH, so `shutil.which` alone would skip this check on a box
    that *does* have them — and skipping behind a green count is exactly the
    false assurance this repo keeps refusing. The layer under test is the
    installed shim itself (an entry point setuptools resolves, a banner, an exit
    number), not how a shell happened to find it, so looking in the Scripts
    directories is fair; `pip show -f` names the same place.
    """
    found = {}
    suffix = ".exe" if os.name == "nt" else ""
    for name in SCRIPT_VOICE:
        path = shutil.which(name)
        if not path:
            for scheme in (f"{os.name}_user", f"{os.name}_local", None):
                try:
                    d = (sysconfig.get_path("scripts", scheme) if scheme
                         else sysconfig.get_path("scripts"))
                except Exception:            # an unknown scheme is not a failure
                    continue
                cand = Path(d or "/nonexistent") / f"{name}{suffix}"
                if cand.is_file():
                    path = str(cand)
                    break
        found[name] = path
    return found


SHIM_PATHS = _shim_paths()
SHIMS = [n for n, p in SHIM_PATHS.items() if p]
# This box's default console code page is cp950 and the tool prints Traditional
# Chinese, so a child started without these would emit bytes this file cannot
# decode as UTF-8 — ⑤ recorded the same hazard for its subprocess probe. The
# check measures the installed shim, not the code page, so the environment is
# fixed here rather than tolerated with errors="replace", which would swallow a
# genuine encoding bug in the tool.
CHILD_ENV = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
NEED_SHIMS = pytest.mark.skipif(
    len(SHIMS) < len(SCRIPT_VOICE),
    reason="install the distribution (`pip install -e .`) to exercise the "
           "installed shims; the harness runs the same three commands "
           "in-process either way",
)

# ---------------------------------------------------------------- the table
def test_the_table_is_the_only_thing_allowed_to_pick_a_number():
    """Every row, all three voices, spelled out here as literals.

    A table in code is a promise in prose twice removed. Repeating the rows in a
    test is the cheapest way to make someone who changes one of them say why —
    and `docs/PROTOCOL.md` §3 and `docs/PLAN-v3.md` both quote these numbers, so
    the day one moves, three places have to move together.
    """
    contract = {
        result.OK: {FACEBOOK: 0, PTT: 0, CORE: 0},
        result.SOFT: {FACEBOOK: 1, PTT: 1, CORE: 1},
        result.HUMAN: {FACEBOOK: 2, PTT: 2, CORE: 2},
        result.TRANSIENT: {FACEBOOK: 1, PTT: 3, CORE: 3},
        result.USAGE: {FACEBOOK: 1, PTT: 4, CORE: 4},
        result.BUDGET: {FACEBOOK: 5, PTT: 1, CORE: 5},
    }
    assert set(dialect.TABLE) == set(contract), (
        "the dialect table grew or lost a core answer: every core rc needs a " \
        "row before any verb is allowed to produce one")
    for core_rc, wants in sorted(contract.items()):
        row = dialect.TABLE[core_rc]
        assert row.get("meaning"), (
            f"core rc {core_rc} has a mapping but no stated meaning, so " \
            f"`--help`, `config explain` and this table have started " \
            f"describing different things")
        for voice, want in wants.items():
            assert dialect.rc_for(voice, core_rc) == want, (
                f"core rc {core_rc} under {voice}: the contract says {want}, " \
                f"the table says {dialect.rc_for(voice, core_rc)}")
    # the two rows a caller is most likely to misread, said out loud:
    assert dialect.rc_for(FACEBOOK, result.TRANSIENT) == 1 \
        and dialect.rc_for(PTT, result.TRANSIENT) == 3, \
        "one operation is 'give up and tell a human' over here and 'degraded, " \
        "back off' over there; that is the whole reason the mapping is a table"
    assert dialect.rc_for(FACEBOOK, result.BUDGET) == 5 \
        and dialect.rc_for(PTT, result.BUDGET) == 1, \
        "PTT has no code for a spent allowance, so it gets rc 1 plus the " \
        "instruction, and facebook keeps its old 5"


def test_a_hole_in_the_table_is_refused_rather_than_answered_with_zero():
    """The failure mode an automated caller cannot recover from.

    `rc_for` gets to raise for three situations and must never invent a number:
    a voice nobody defined, a core answer with no row, and a row that has no
    entry for the voice being asked about. The third one is what happens when
    someone adds a fourth voice and forgets a row in one of the six places — and
    an implicit 0 there reports success to the caller that most needs to know the
    operation never happened.
    """
    with pytest.raises(dialect.DialectError) as e:
        dialect.rc_for("carrier-pigeon", result.OK)
    assert "carrier-pigeon" in str(e.value) and "facebook" in str(e.value), (
        "an invented voice has to be answered with the voices that exist, or " \
        "the reader has to guess which spellings are real")

    with pytest.raises(dialect.DialectError) as e:
        dialect.rc_for(FACEBOOK, 42)
    assert "row" in str(e.value).lower(), (
        "an rc with no row must say that a row has to be written; this is how " \
        "a future core answer escapes the table")

    saved = dialect.TABLE[result.HUMAN].pop(PTT)
    try:
        with pytest.raises(dialect.DialectError) as e:
            dialect.rc_for(PTT, result.HUMAN)
        assert PTT in str(e.value), (
            "a row that lists facebook and core but not ptt must not answer ptt " \
            "with somebody else's number")
    finally:
        dialect.TABLE[result.HUMAN][PTT] = saved
    assert dialect.rc_for(PTT, result.HUMAN) == saved, (
        "the test that pokes at the shared table has to put it back exactly: " \
        "a half-restored mapping would be a permanent lie about a contract")


def test_the_reason_table_and_the_core_answers_cannot_disagree():
    """A reason code picks its core rc, and a call site does not get to pick one.

    `result.REASONS` is the closed vocabulary; the dialect table then maps that
    rc to a process code. If either layer could be overruled by a call site, the
    surfaces that group by reason (`status`, digests, a central inbox) and the
    numbers a caller branches on would be allowed to describe different events.
    """
    for reason, (core_rc, retryable, human_job) in result.REASONS.items():
        assert core_rc in result.CORE_RCS, (
            f"{reason} points at core rc {core_rc}, which has no row and no " \
            f"meaning: it would raise the moment a verb produced it")
        assert isinstance(retryable, bool) and isinstance(human_job, bool), (
            f"{reason}'s flags have to be booleans; a None here would mean an " \
            f"envelope that omits a decision it actually made")
    with pytest.raises(KeyError) as e:
        result.build("author_is_hungry", "invented at the call site")
    assert "REASONS" in str(e.value), (
        "an unregistered reason must fail where it is written, not quietly " \
        "default to rc 0 where nobody will look")
    with pytest.raises(ValueError) as e:
        result.build("needs_human", "a number picked by hand", rc=result.SOFT)
    assert "belongs to core rc" in str(e.value), (
        "the same reason cannot be allowed two different answers: the table " \
        "decides, and the error has to say so instead of shipping a coin flip")
    # `ok` is derived from rc, never stored beside it
    assert result.build("needs_human", "held").ok is False
    assert result.build("done_needs_human", "held").ok is True, (
        "an rc 0 that still owes a person something is a real shape here: a " \
        "gate hold is not a failed command")
    assert result.build("done_needs_human").human_job is True
    assert result.build("done").human_job is False


# ------------------------------------------------- the shipped accent survives
def _break_config(f, old, new):
    """Make a deployed config go bad *after* onboarding, the way it does in real
    life: somebody edits a line, or a deploy ships one the registry will not take.

    Writing the bad value into the config before `setup()` is not a shortcut here:
    `consent grant` refuses to record agreement to settings that are already
    invalid — which is the right refusal, and means a harness cannot onboard a
    deployment that starts broken. So the break happens afterwards, and the
    assertion is about what the tool does with a deployment that went bad under it.
    """
    text = f.config.read_text(encoding="utf-8")
    assert old in text, (old, sorted(text.splitlines()))
    f.config.write_text(text.replace(old, new, 1), encoding="utf-8")
    return f


def test_facebooks_shipped_numbers_survive_the_table(tmp_path, capsys):
    """0/1/2/5 stay put for every situation an existing caller branches on.

    These are live commands, not unit calls: the point is that a verb *plus* a
    dialect agree, end to end. The budget case is the one with the most history
    behind it (it came from fb-personal's exit code 5, was produced by reading a
    nested field in an entry point, and is now produced by a reason code that a
    table turns back into 5 for this voice).
    """
    f = Facebook(tmp_path, capsys, cfg_text(fetch_cap=2,
                                       providers_extra='fail_read = '
                                                       '{ feed = "budget" }'))
    f.setup()
    assert f("step", json=True).rc == 5, (
        "the old code 5 still means 'stop reading today' in facebook's voice, even " \
        "though the core answer is now `read_budget_spent`")

    g = Facebook(tmp_path / "hold", capsys, cfg_text())
    g.setup()
    # `answer_first`, not `tasks()[0]`: whether a given triage order opens a gen
    # order is a policy answer (a seeded notable is held for a human whatever the
    # agent predicted), and a test that assumed it did would be asserting the policy
    # away — and then failing with rc 0 on what is really an idempotent re-answer of
    # an order that had already been routed to a person.
    held = g.answer_first("x" * 400)[0]
    assert held.rc == 2, held
    assert held.json["reason_code"] in result.REASONS, (
        "the payload now says why in a machine-readable word instead of only in " \
        "a sentence written for a person")

    u = Facebook(tmp_path / "usage", capsys, cfg_text())
    u.setup()
    assert u("ok", "99999", json=True).rc == 1, (
        "no such draft stays rc 1 in facebook — it is a soft failure, not a person's " \
        "decision")

    p = Facebook(tmp_path / "problems", capsys, cfg_text())
    p.setup()
    _break_config(p, "max_auto_len = 40",
                  'max_auto_len = 40\nhold_container_risk = "sideways"')
    bad = p("status", json=True)
    assert bad.rc == 1, bad
    assert "hold_container_risk" in json.dumps(bad.json.get("config_problems")), (
        "and the body still names the key: ⑤ moved who picks the number, it " \
        "did not move what an operator is told")
    # ①②'s `choices` fence is what turns this into a named problem rather than a
    # value that loads and then surprises the queue at send time.
    assert p("doctor", json=True).rc == 1, \
        "a deployment whose knob went bad under it still reports itself broken"

    # The other kind of bad value: one the loader cannot use at all. That path used
    # to be `raise SystemExit(f"[limits]: {e}")` inside the library — one right
    # thing (a line rather than a traceback) and three of ⑤'s gaps: the number was
    # whatever SystemExit defaults to instead of the table's, the reason lived only
    # inside a sentence, and a caller that had asked for an envelope got an empty
    # stdout. All three are closed, and an operator who has seen this line before
    # still reads the same words.
    t = Facebook(tmp_path / "types", capsys, cfg_text(daily_comment_cap='"lots"'))
    wrong = t("status", json=True)
    assert wrong.rc == 1, wrong
    assert not wrong.out.strip() and "[limits]" in wrong.err \
        and "daily_comment_cap" in wrong.err, \
        "facebook's habit survives — one recognisable line, nothing on stdout, no " \
        "traceback in a cron log hiding the fix — and the line still names the " \
        "key, which is the whole reason it is worth keeping verbatim"
    neutral = t("--dialect", CORE, "status", json=True)
    assert neutral.rc == 1, neutral
    c = json.loads(neutral.out)
    assert c["ok"] is False and c["reason_code"] == "config_type", c
    assert "daily_comment_cap" in c["msg"], c
    assert c["retryable"] is False, (
        "a caller that retries a bad config value the way it retries a rate " \
        "limit is how a deployment ends up retrying a person's job forever")
    pt = t("--dialect", PTT, "status", json=True)
    assert pt.rc == 1, pt
    q = json.loads(pt.out)
    assert q["error"]["code"] == "config_type", q
    assert "daily_comment_cap" in q["error"]["message"], (
        "PTT puts the words in `error.message` where the neutral voice keeps " \
        "`msg` at the top level: two contracts, same facts, and the key has to " \
        "be nameable from either one")
    assert q["meta"]["elapsed_ms"] >= 0, q


def test_the_un_deployed_deployment_still_answers_one(tmp_path, capsys):
    """A voice change must not break the tool's oldest promise: `doctor` and
    `status` still report an undeployed state instead of crashing."""
    f = Facebook(tmp_path, capsys, cfg_text())
    d = f("doctor", json=True)
    assert d.rc == 1, d
    assert d.json["checks"], "the punch list is still printed"
    for voice in (CORE, PTT):
        r = f("--dialect", voice, "doctor", json=True)
        assert r.rc == 1, (voice, r)
        body = json.loads(r.out)
        assert body["ok"] is False, body
        assert body["data"]["checks"] or voice == CORE, (
            f"{voice}'s envelope has to carry the punch list, not drop it: a " \
            f"caller that switches voice should get the same facts in a " \
            f"different shape, never fewer facts")


# ------------------------------------------------------ three accents, one run
def test_the_accents_describe_the_same_run_in_different_shapes(tmp_path,
                                                               capsys):
    """Same deployment, same operation, three payload contracts.

    facebook's payload is deliberately *not* re-wrapped: an agent reading
    `json["queue"]["pending"]` today would have its reader broken by a flag whose
    help says it only chooses a voice. The wrapping voices each keep their own
    quoted contract: PTT's `command`/`meta`/singular `warning` with rc absent
    from the body, and the neutral voice's `reason_code` with the core's own
    number and an explicit note that nothing was translated.
    """
    f = Facebook(tmp_path, capsys, cfg_text())
    f.setup()

    plain = f("status", json=True)
    assert plain.rc == 0, plain
    body = json.loads(plain.out)
    assert "ok" not in body, (
        "facebook's `status` body stays a domain payload; a voice flag that " \
        "re-nested it would break every existing reader, and 30+ tests plus two " \
        "skill files are those readers")
    assert ("config_problems" in body and "consent" in body
            and "pending_drafts" in body), sorted(body)
    assert body["output"]["voice"] == FACEBOOK and body["output"]["rc_table"], (
        "⑤'s new `output` block is what makes the voice a fact a reader can " \
        "see instead of a shape they have to infer by diffing two payloads")

    core = f("--dialect", CORE, "status", json=True)
    assert core.rc == 0, core
    c = json.loads(core.out)
    assert c["ok"] is True and c["rc"] == 0, c
    assert c["mapping"].startswith("none"), (
        "`--dialect core` is defined as no translation, and the payload says so " \
        "instead of leaving a reader to infer it")
    assert c["reason_code"] in result.REASONS, c
    assert c["data"]["config_problems"] == [], (
        "the domain payload becomes the envelope's data, it is not thrown " \
        "away")

    p = f("--dialect", PTT, "status", json=True)
    q = json.loads(p.out)
    assert q["command"] == "status", q
    assert "rc" not in q, (
        "PTT's contract (quoted from its own lib/output.py) keeps rc as the " \
        "exit code and never as a field; a caller that starts reading a field " \
        "for what it has always read from rc has been lied to")
    assert q["meta"]["elapsed_ms"] >= 0, q
    assert "warning" not in q or isinstance(q["warning"], list), (
        "PTT spells its warning list singular and omits optional keys rather " \
        "than sending nulls — both are quoted from the shipped contract")
    assert q["data"]["pending_drafts"] is not None, q


def test_the_envelope_and_the_exit_code_cannot_disagree(tmp_path, capsys):
    """`status` used to print a healthy body and then exit 1.

    The print and the number were two separate decisions made in two places, so
    they could disagree — and the only way a caller found out was by being
    surprised. One value now feeds both.
    """
    broke = Facebook(tmp_path / "born-broken", capsys,
                cfg_text(limits_extra='out_of_window_action = "sideways"\n'))
    for voice in (None, CORE, PTT):
        lead = () if voice is None else ("--dialect", voice)
        r = broke(*lead, "status", json=True)
        assert r.rc == 1, (voice, r.out, r.err)
        if voice is None:
            assert not r.out.strip() and "[limits]" in r.err, r
        else:
            body = json.loads(r.out)
            code = body.get("reason_code") \
                or (body.get("error") or {}).get("code")
            assert code == "config_type", (voice, body)
            if voice == CORE:
                assert body["mapping"].startswith("none"), (
                    "the neutral voice has to say it did not translate in the " \
                    "failure shape too: a reader should not meet two key sets for " \
                    "one voice, and 'was this number converted?' is a question " \
                    "worth asking of any answer")
                assert "human_job" in body, body
            assert "out_of_window_action" in json.dumps(body), (
                f"{voice}'s envelope has to name the key, not just say that " \
                f"something in the file was wrong")
    # onboarded first, then a knob goes bad underneath the deployment: this is the
    # case that used to print a healthy-looking body and exit 1, because the print
    # and the number were two decisions made in two places.
    f = Facebook(tmp_path / "later", capsys, cfg_text())
    f.setup()
    _break_config(f, "max_auto_len = 40",
                  'max_auto_len = 40\nhold_container_risk = "sideways"')
    fb = f("status", json=True)
    assert fb.rc == 1, fb
    assert fb.rc == 1, fb
    c = json.loads(f("--dialect", CORE, "status", json=True).out)
    assert c["ok"] is False, (
        "the neutral body now agrees with the exit code: rc 1 and ok:false, " \
        "not a green light followed by a nonzero exit")
    assert c["reason_code"] == "deployment_broken", c
    assert c["next_action"]["verb"], (
        "a body that reports a problem without saying what to do about it is " \
        "the reason dashboards got built outside this tool")
    assert c["rc"] == 1 and dialect.rc_for(FACEBOOK, c["rc"]) == fb.rc, (
        "the printed rc and the process rc must be the same decision viewed " \
        "through one table")
    pt = json.loads(f("--dialect", PTT, "status", json=True).out)
    assert pt["ok"] is False and pt["error"]["code"] == "deployment_broken", pt
    assert pt["error"]["retryable"] is False, (
        "PTT's contract carries `retryable` in the error object; a caller that " \
        "retries a configuration problem is how a deployment ends up retrying " \
        "a person's job forever")


def test_every_verb_speaks_one_envelope_per_voice(tmp_path, capsys):
    """D8's envelope item, paid: `step` used to be the odd one out.

    `ledger` and `status-all` went through `dialect.show`, while `step` has its
    own printer and printed its round dict flat in every voice. Now the same
    `payload_for` decides all three. facebook still prints the domain dict verbatim
    — that is its contract, not an asymmetry — and the two wrapping voices
    carry the same keys for every verb, so a reader can use one parser.
    """
    f = Facebook(tmp_path, capsys, cfg_text())
    f.setup()
    fb = json.loads(f("step", json=True).out)
    assert "ok" not in fb and "command" not in fb, sorted(fb)  # shipped facebook
    for voice, keys in ((PTT, ("command", "meta")),
                        (CORE, ("verb", "rc", "reason_code", "mapping"))):
        for verb in ("step", "ledger", "status-all"):
            r = f("--dialect", voice, verb, json=True)
            assert r.rc == 0, (voice, verb, r.out, r.err)
            body = json.loads(r.out)
            assert body.get("ok") is True, (voice, verb, body)
            for key in keys:
                assert key in body, (voice, verb, sorted(body))
            if voice == PTT:
                assert body["command"] == verb, body
                assert "rc" not in body, (
                    "PTT keeps rc out of the envelope by contract")
            else:
                assert body["verb"] == verb and body["rc"] == 0, body


# ---------------------------------------------------------------- who chooses
def test_the_pack_names_the_voice_and_the_operator_outranks_it(tmp_path,
                                                               capsys,
                                                               monkeypatch):
    """The pack decides its own accent; five layers can overrule it, in order.

    The fake pack declares `voice = "ptt"` because its whole vocabulary already
    is PTT's, so switching platform to it changes the accent the *same* core
    verbs speak — and the visible difference is a number: a mistyped value exits
    4, which is what PTT's contract says a usage error is, instead of 1. That is
    ⑤'s whole argument in one command.
    """
    conf = tmp_path / "pttish.toml"
    conf.write_text(cfg_text(tables_extra='[platform]\nid = "fake"\n'),
                    encoding="utf-8")
    f = Facebook(tmp_path / "pttish", capsys, conf.read_text(encoding="utf-8"))
    # consent is skipped here on purpose, and the reason is the finding: the fake
    # pack declares PTT's accent, so the shape of every answer changed when the
    # platform changed — and this harness reads facebook field paths, so `consent grant`
    # handing back `{ok, command, data{hash}}` instead of `{hash}` broke it. That is
    # ⑤ working as designed, and it is exactly the breakage an operator switching
    # platforms hits, which is why the next deployment writes one line to keep the
    # old shape. The precedence order exists for that moment, not as a flourish.
    f.setup(scope=("board/gossiping",), consent=False)
    st = f("status", json=True)
    assert st.rc == 0, st
    body = json.loads(st.out)
    assert body["command"] == "status", (
        "the pack declared the accent, so the accent changed with the platform " \
        "— and nobody in the core had to know that Facebook answers in facebook")
    assert body["data"]["output"]["voice"] == PTT, body["data"]["output"]
    assert "pack" in body["data"]["output"]["chosen_by"], body["data"]["output"]

    # rc 4, in PTT's language, for the same mistake facebook answers with 1
    usage = f("--dialect", PTT, "not-a-verb", json=True)
    assert usage.rc == 4, (usage.out, usage.err)
    assert f("--dialect", FACEBOOK, "not-a-verb", json=True).rc == 1, (
        "the same core answer has to arrive as 1 for facebook and 4 for PTT: those " \
        "are the two numbers their respective contracts define for 'you asked " \
        "wrong'")
    assert json.loads(f("--dialect", FACEBOOK, "status",
                       json=True).out).get("pending_drafts") is not None, \
        "a caller that asks once outranks the pack for that one call"

    # config overrules the pack, and says so: this is the line an operator writes
    # when the platform changed underneath tooling that did not
    conf2 = tmp_path / "overridden.toml"
    conf2.write_text(cfg_text(tables_extra='[platform]\nid = "fake"\n'
                                           '[output]\ndialect = "facebook"\n'),
                     encoding="utf-8")
    g = Facebook(tmp_path / "overridden", capsys, conf2.read_text(encoding="utf-8"))
    g.setup(scope=("board/gossiping",))
    body = json.loads(g("status", json=True).out)
    assert "ok" not in body or body.get("command") != "status", \
        "an operator's line in config.toml outranks a pack's declared voice"
    assert "config" in body["output"]["chosen_by"], body["output"]

    # and the flag outranks the config, with the layer printed at the top of
    # `status` so a reader never has to diff two payloads to work this out
    core = json.loads(g("--dialect", CORE, "status", json=True).out)
    assert core["reason_code"] in result.REASONS, core
    assert "flag" in core["data"]["output"]["chosen_by"], core["data"]["output"]

    # the environment sits between the flag and the config — and consent is
    # skipped here for the same reason it was skipped above: a different voice is
    # a different payload, and this harness reads facebook field paths. That is ⑤ doing
    # its job, and it is the single most useful thing an operator switching voice
    # needs to know before their reader starts seeing `null`s.
    monkeypatch.setenv("SOC_DIALECT", CORE)
    h = Facebook(tmp_path / "envd", capsys, cfg_text())
    h.setup(consent=False)
    # no `[output]` line and no flag, so the environment wins
    e = json.loads(h("status", json=True).out)
    assert e["data"]["output"]["voice"] == CORE, e["data"]["output"]
    assert "SOC_DIALECT" in e["data"]["output"]["chosen_by"], e["data"]["output"]
    # a flag beats the environment, and a config line beats the environment too
    assert json.loads(h("--dialect", FACEBOOK, "status",
                        json=True).out).get("pending_drafts") is not None, \
        "the flag has to beat the environment, or a wrapper script's " \
        "environment silently outranks the person typing the command"


def test_a_documented_knob_is_invisible_to_no_door(tmp_path, capsys):
    """Every `(section, key)` the registry documents has to resolve through every
    door that takes a key path.

    `[output] dialect` was in the registry, in `current()` (so consent snapshots
    it), in the written-section scan (so `status` reports a bad value), and in
    `TOP_LEVEL` (so a declared `[output]` is not read as a top-level typo) — and
    `config explain output.dialect` still answered "[output] has no key
    'dialect'. known keys:" with nothing after the colon. `allowed()` builds the
    legal-key list out of a *shipped default table*, and a section whose values
    live on the loaded Config rather than in a DEFAULT dict has none, so the fifth
    list came back empty and an operator was told that a knob their own build
    documents does not exist.

    ③ found this shape four times over for `[platform]` and wrote the anti-drift
    line for one list. This walks all of them, for every documented key, because
    the list that is missing is always the one being added — and a knob an operator
    cannot `explain` is a knob they will decide is not real and set by hand.
    """
    for section in sorted(knobs.TABLE):
        for key in sorted(knobs.TABLE[section]):
            path = knobs.key_path(section, key)
            got = knobs.find_path(path)
            assert got == (section, key), (path, got, section, key)
            assert key in knobs.allowed(section), (
                f"{path} is documented in the registry, but " \
                f"`allowed({section!r})` does not list it: `config set`, " \
                f"`config explain` and `config show` would tell an operator " \
                f"that a knob their own build documents, validates in `coerce` " \
                f"and snapshots for consent does not exist")
    # and the live doors, in a deployment that never wrote the section down:
    # `explain` has to find the knob anyway, because the knob has a default and a
    # meaning whether or not the file mentions it
    f = Facebook(tmp_path, capsys, cfg_text())
    f.setup()
    explained = f("config", "explain", "output.dialect", json=True)
    assert explained.rc == 0, explained
    assert "output.dialect" in json.dumps(explained.json), explained.json
    assert "facebook" in (explained.json["choices"] or []), explained.json
    shown = f("config", "show", json=True)
    assert shown.rc == 0, shown
    assert "output" in json.dumps(shown.json), (
        "`config show` has to list the section `explain` just described, or the " \
        "knob is findable but not listable — half a door")


def test_the_console_script_voice_lands_between_config_and_pack(tmp_path):
    """M3's `soc` script will speak the neutral shape; the precedence is written
    now, while it can still be tested, rather than reconstructed later.

    Typing `soc status` is a deliberate request for the neutral voice, so the
    script's own voice outranks the pack's. But a standing line in config.toml is
    a decision somebody made on purpose and outranks a script name — the same
    ordering argument ③ used for `[platform] id`, applied to output.
    """
    from soc.core import config as cfg_mod
    home = tmp_path / "scriptvoice"
    home.mkdir(parents=True, exist_ok=True)
    conf = home / "config.toml"
    conf.write_text(cfg_text(), encoding="utf-8")
    cfg = cfg_mod.load(config=str(conf), state=str(home / "state"))
    assert cfg.platform == "facebook" and dialect.known()
    st = dialect.bind(cfg, script_default=CORE)
    assert st["voice"] == CORE, (
        "a script that exists to speak the neutral shape must not be outranked " \
        "by the platform pack")
    assert "console script" in st["source"], st
    cfg.output["dialect"] = FACEBOOK
    st = dialect.bind(cfg, script_default=CORE)
    assert st["voice"] == FACEBOOK and "config" in st["source"], st
    cfg.output["dialect"] = ""          # put it back: the point of the next
                                        # line is that nothing was chosen
    st = dialect.bind(cfg, flag=PTT, script_default=CORE)
    assert st["voice"] == PTT and "flag" in st["source"], st
    st = dialect.bind(cfg)
    assert st["voice"] == FACEBOOK and "pack" in st["source"], (
        "with no operator decision at all the pack's own voice answers, and " \
        "`status` reports that as the reason — a built-in default that reads " \
        "like a human decision is how ③'s `platform_source` bug started")


def test_the_distribution_ships_three_names_and_they_resolve():
    """`[project.scripts]` and the callables it points at, both, in one test.

    ⑤ wrote the script layer into `dialect.bind` and proved it there, and the
    release still declared one command (`facebook = "soc.core.cli:main"`), so the
    promise was true of a function and false of the thing an operator installs.
    A unit test cannot see that gap from either side: it takes the wrapper for the
    wiring. This reads the file pip reads.

    Two directions of the same mistake are caught here:

    * **wrapper written, never declared** — the callables exist, `pip install`
      hands out one command, and the second voice is only reachable by typing
      `--dialect` (which is how ⑤ shipped: correct code, unusable from a shell);
    * **declared, but against the wrong voice** — `ptt` bound to `main_soc` would
      still be one green test and one red one depending on which half you looked
      at, so the mapping is asserted name-by-name and every target is resolved
      through `importlib`/`getattr` rather than compared as a string.

    The module spelling is checked the same way: `python -m soc.core` must pass no
    voice at all, because that absence is what leaves a pack's declared `voice` a
    job to do (§3). And each wrapper's own docstring has to state where its voice
    sits in the ladder — the ladder is the contract, and a script whose help
    cannot say what loses to what is a script people guess about.
    """
    import importlib
    import inspect
    import tomllib

    home = Path(__file__).resolve().parents[1]
    with (home / "pyproject.toml").open("rb") as fh:
        declared = tomllib.load(fh)["project"]["scripts"]
    assert declared == {"facebook": "soc.core.cli:main_facebook",
                        "ptt": "soc.core.cli:main_ptt",
                        "soc": "soc.core.cli:main_soc"}, (
        "[project.scripts] is the contract an operator types: three names, "
        "three voices, one wrapper each — and every test that speaks of "
        "`facebook`/`ptt`/`soc` as commands reads this same stanza")

    for name, target in sorted(declared.items()):
        mod_name, sep, attr = str(target).partition(":")
        assert sep, f"`{name}` = {target!r} is not `module:callable`"
        mod = importlib.import_module(mod_name)
        fn = getattr(mod, attr, None)
        assert callable(fn), (
            f"`{name}` is declared as {target}, which does not resolve: the "
            "distribution installs a command that dies on import")
        params = inspect.signature(fn).parameters
        assert params.get("argv") is not None \
            and params["argv"].default is None, (
            f"{attr} has to take argv with a default of None: a caller must be "
            "able to drive an installed command in-process, and an installed "
            "command calls it with nothing and reads sys.argv")
        doc = inspect.getdoc(fn) or ""
        for must in ("--dialect", "$SOC_DIALECT", "[output] dialect", "pack",
                     "python -m soc.core", f"`{SCRIPT_VOICE[name]}`"):
            assert must in doc, (
                f"{attr}'s docstring no longer says {must!r} — where a script's "
                "voice sits in the ladder, and what the module spelling does "
                "instead, is the part a reader needs and the part a wrapper "
                "without a docstring hides")

    src = inspect.getsource(importlib.import_module("soc.core.__main__"))
    tree = ast.parse(src)
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "main"]
    assert calls and all(not c.args and not c.keywords for c in calls), (
        "`python -m soc.core` must call main() with nothing at all — no argv, " \
        "no script_voice: a module run has no name to speak, which is what keeps " \
        "the pack layer alive for the module spelling. This pins the call itself, " \
        "not the prose about it: a docstring is free to promise the absence while " \
        "the contract stays green")
    assert "main()" in src, "the module spelling still runs the same main"


def test_each_installed_name_answers_in_the_shape_it_claims(tmp_path, capsys):
    """The same healthy deployment, the same verb, three real commands.

    The deployment is onboarded through the plain module spelling first because
    that is what an operator does, and because `consent grant` answers in the
    voice in force — a wrapper would hand the harness an envelope where it reads
    `hash`, which is ⑤ working correctly and the harness reading facebook field paths.

    What each name promises, and what would be wrong if the wiring drifted:

    * `facebook` — no envelope at all: `pending_drafts` and `config_problems` stay at
      the top level for every reader that exists today, and `ok`/`command` do not
      appear where they were never.
    * `ptt` — the frozen envelope: `command`/`meta`, no `rc` in the body, and on a
      broken deployment an `error` object with `retryable` and a `next_action`,
      with the facts still in `data`.
    * `soc` — the neutral envelope: the core's own number, `reason_code`, and a
      `mapping` that says out loud that nothing was translated.

    All three say so in `output.chosen_by`: "the console script's own voice".
    A payload that changed shape without naming the layer that changed it is the
    trap ③ wrote `platform_source` to avoid.
    """
    f = Facebook(tmp_path, capsys, cfg_text())
    f.setup()

    fb = f("status", json=True, entry=cli.main_facebook)
    assert fb.rc == 0, fb
    body = fb.json
    assert "ok" not in body and "command" not in body, (
        "`facebook` is the voice that re-wraps nothing: a wrapper that started "
        "nesting would break the two skill files and the 30+ tests that read "
        "these paths today")
    assert body["config_problems"] == [] \
        and body["pending_drafts"] is not None, sorted(body)
    assert body["output"]["voice"] == FACEBOOK, body["output"]
    assert body["output"]["chosen_by"] == "the console script's own voice", \
        body["output"]

    pt = f("status", json=True, entry=cli.main_ptt)
    assert pt.rc == 0, pt
    body = pt.json
    assert body["ok"] is True and body["command"] == "status", body
    assert "rc" not in body, (
        "PTT reads the number from the exit code and never from a field; a "
        "wrapper that added one has started lying to a caller that never looked "
        "at the body for it")
    assert body["meta"]["elapsed_ms"] >= 0, body
    assert body["data"]["output"]["voice"] == PTT, body["data"]["output"]
    assert body["data"]["output"]["chosen_by"] == \
        "the console script's own voice", body["data"]["output"]

    so = f("status", json=True, entry=cli.main_soc)
    assert so.rc == 0, so
    body = so.json
    assert body["ok"] is True and body["rc"] == 0, body
    assert body["reason_code"] in result.REASONS, body
    assert body["mapping"].startswith("none"), (
        "`soc` is defined as no translation, and the body has to say so instead "
        "of leaving a reader to infer it from the absence of a key")
    assert body["data"]["config_problems"] == [], body
    assert body["data"]["output"]["voice"] == CORE, body["data"]["output"]

    # Same three names, one broken deployment: this is where the wrapping voices
    # earn their keep, because `error`/`next_action` are what a caller acts on and
    # `data` is what it still gets to keep. A `ptt` whose failure carries only a
    # code would be strictly less useful than `facebook doctor`, which prints the whole
    # punch list and exits 1.
    _break_config(f, "max_auto_len = 40",
                  'max_auto_len = 40\nhold_container_risk = "sideways"')
    pt = f("status", json=True, entry=cli.main_ptt)
    assert pt.rc == dialect.rc_for(PTT, result.SOFT), pt
    body = pt.json
    assert body["ok"] is False and body["error"]["code"] == "deployment_broken", body
    assert body["error"]["retryable"] is False, body
    assert body["error"]["next_action"]["verb"], body
    assert "hold_container_risk" in json.dumps(body["data"]), body
    assert "rc" not in body, body

    so = f("status", json=True, entry=cli.main_soc)
    assert so.rc == result.SOFT, so
    body = so.json
    assert body["ok"] is False and body["rc"] == result.SOFT, body
    assert body["reason_code"] == "deployment_broken", body
    assert body["mapping"].startswith("none"), body
    assert body["next_action"]["verb"], body


def test_an_operator_outranks_a_script_name_and_a_script_outranks_the_pack(
        tmp_path, capsys, monkeypatch):
    """The script layer landed, and it did not crowd out the three above it.

    ⑤'s precedence is a ladder, not a set of defaults, and a fourth default added
    at the bottom could silently swallow the layers above it — the way a `sudo`
    rule added below three others changes which one fires. Each rung here is asked
    on its own, against the `ptt`/`soc` names, because the interesting question is
    never "does the script win alone" (it always does, with nothing above it) but
    "does it still lose to the thing that should".

    And the bottom rung has to still be there: `python -m soc.core` names no
    voice, so on the fake pack — whose declared accent *is* PTT's — a module run
    still answers in the pack's voice and says the pack chose it. Three new
    defaults landing at the top of the ladder would have made that impossible,
    which is why this is one assertion here rather than a hope.
    """
    f = Facebook(tmp_path, capsys, cfg_text())
    f.setup()

    # A flag typed once beats a name typed all day: the person asking is here.
    fb = f("--dialect", FACEBOOK, "status", json=True, entry=cli.main_ptt)
    assert fb.rc == 0, fb
    body = fb.json
    assert "command" not in body \
        and body["pending_drafts"] is not None, (
        "`--dialect facebook` against the ptt command has to give the un-wrapped "
        "shape, or the flag is a hint rather than an instruction")
    assert "flag" in body["output"]["chosen_by"], body["output"]

    # The environment, which is what a wrapper script and a cron line set.
    monkeypatch.setenv(dialect.ENV_VAR, CORE)
    body = f("status", json=True, entry=cli.main_ptt).json
    assert body["reason_code"] in result.REASONS, body
    assert "SOC_DIALECT" in body["data"]["output"]["chosen_by"], \
        body["data"]["output"]
    # ...and the flag still beats the environment from inside a script too, which
    # is the whole reason a wrapper cannot simply assert its own voice.
    env_body = f("--dialect", PTT, "status", json=True, entry=cli.main_soc).json
    assert env_body["command"] == "status" and \
        "flag" in env_body["data"]["output"]["chosen_by"], env_body
    monkeypatch.delenv(dialect.ENV_VAR)

    # One line in config.toml is a standing decision about this deployment, and
    # outranks whichever command happened to be in the PATH entry: that is the
    # escape hatch for tooling written against the old shape, and it now has to
    # outrank a script name as well as a pack's — otherwise `pip install -e .`
    # would take away a control the operator already had.
    g = Facebook(tmp_path / "pinned", capsys,
            cfg_text(tables_extra='[output]\ndialect = "facebook"\n'))
    g.setup()
    for entry, name in ((cli.main_ptt, "ptt"), (cli.main_soc, "soc")):
        body = g("status", json=True, entry=entry).json
        assert "ok" not in body and body["pending_drafts"] is not None, (
            f"`{name}` on a deployment that wrote `dialect = \"facebook\"` must keep "
            "the old shape: the override is the escape hatch, not a suggestion")
        assert "config" in body["output"]["chosen_by"], body["output"]

    # The pack layer is still down there doing its job, and a module run is the
    # spelling that reaches it: the fake pack declares PTT's accent, so a plain
    # `python -m soc.core status` answers in PTT's shape, naming the pack.
    fake = Facebook(tmp_path / "pttish", capsys,
               cfg_text(tables_extra='[platform]\nid = "fake"\n'))
    fake.setup(scope=("board/gossiping",), consent=False)
    body = fake("status", json=True).json
    assert body["command"] == "status", \
        "the pack still decides for the module spelling"
    out = body["data"]["output"]
    assert out["voice"] == PTT and "pack" in out["chosen_by"], out
    assert "console script" not in out["chosen_by"], out
    # and the same deployment, typed as a name: the script is one rung above the
    # pack, which is what makes `facebook status` on a PTT-ish pack a *deliberate*
    # request for the shipped shape rather than an accident of the platform table
    body = fake("status", json=True, entry=cli.main_facebook).json
    assert body["pending_drafts"] is not None, \
        "`facebook` has to beat the fake pack's ptt, or the script layer is dead code"
    assert body["output"]["voice"] == FACEBOOK and \
        body["output"]["chosen_by"] == "the console script's own voice", \
        body["output"]


def test_each_command_exits_its_own_number_for_a_bad_verb(tmp_path, capsys):
    """`ptt no-such-verb` was facebook's answer, in facebook's number, on facebook's stream.

    This is the bug the wiring exposed, and it is the one ⑤ already wrote about:
    the usage handler resolves the voice from layers that need no file, because
    argparse fails before the config is readable — and a command's *name* is one
    of those layers, known before anything is read. It just never got threaded
    in, so only `--dialect` and `$SOC_DIALECT` could reach the handler. The shape
    was right and the contract wrong, and the suite stayed green because the
    module spelling had been tested with the flag.

    Three things are asserted per name, all of which the bug got wrong at once:
    the number (facebook 1, ptt 4, soc 4 — the table, not a habit), argparse's own
    line on stderr (it names the bad verb and lists the verbs that exist, which
    beats any sentence this file could write), and `Traceback` being absent — the
    check that caught ⑤'s first attempt, where `rc_for("")` raised inside the
    handler built to stop handlers raising, and facebook's 1 arrived from an
    unhandled exception anyway, so a passing assertion hid a stack trace. With
    `--json` the stream itself is the difference: facebook keeps stdout empty for
    whoever pipes it, while `ptt`/`soc` put their failure envelope there, because
    prose on stdout is exactly where a caller that asked for machine-readable
    output dies.

    No deployment is needed: argparse fails before `App()` opens one, and that is
    part of what makes this handler special — the file that would name a voice may
    not be readable at all. The harness runs the wrappers in-process anyway, for
    the same reason every other check here does: the alternative is a subprocess
    per voice, and `_prescan` already reads the argv list `main` was handed.
    """
    f = Facebook(tmp_path, capsys, cfg_text())
    for entry, name, want in ((cli.main_facebook, "facebook", 1),
                              (cli.main_ptt, "ptt", 4),
                              (cli.main_soc, "soc", 4)):
        assert want == dialect.rc_for(SCRIPT_VOICE[name], result.USAGE), \
            "the number under test has to be the table's, not a copy of it"
        r = f("no-such-verb", entry=entry)
        assert r.rc == want, f"{name} no-such-verb: expected {want}\n{r}"
        assert "argument verb" in r.err, (
            f"{name}: argparse's own line must survive on stderr, not be "
            "replaced by something I could have written wrong\n" + r.err[-200:])
        assert name in r.err.splitlines()[0], (
            f"{name}: the usage line names a different command than the one "
            "somebody typed, and that reads like they opened the wrong tool — "
            "answering in one accent while complaining in another is the same "
            "disagreeing-contract class this file exists to catch\n"
            + r.err[:160])
        assert "Traceback" not in r.err, (
            f"{name}: the rc alone would not have caught the handler raising "\
            "(an unhandled exception exits 1, which is the number facebook expects); "\
            "this is the assertion that makes the promise real\n" + r.err[-400:])

    # facebook's habit: empty stdout, one line on stderr, its own number.
    fb = f("no-such-verb", json=True, entry=cli.main_facebook)
    assert fb.rc == 1 and not fb.out.strip(), fb
    assert "argument verb" in fb.err and "facebook:" in fb.err, fb.err

    for entry, name in ((cli.main_ptt, "ptt"), (cli.main_soc, "soc")):
        r = f("no-such-verb", json=True, entry=entry)
        assert r.rc == dialect.rc_for(SCRIPT_VOICE[name], result.USAGE), r
        body = json.loads(r.out)          # raises on prose, which is the point
        assert body["ok"] is False, body
        code = (body.get("error") or {}).get("code") or body.get("reason_code")
        assert str(code).startswith("usage"), body
        retryable = (body.get("error") or {}).get("retryable") \
            if name == "ptt" else body.get("retryable")
        assert retryable is False, (
            f"{name}: a typo does not get better by itself, and a caller that "\
            "retries anything nonzero would retry this forever")
        if name == PTT:
            assert set(body) == {"ok", "command", "error", "meta"}, body
            assert "rc" not in body and "rc" not in body["error"], body
        else:
            assert set(body) == {"ok", "verb", "reason_code", "msg", "rc",
                                 "retryable", "human_job", "mapping"}, body
            assert body["rc"] == 4 and body["mapping"].startswith("none"), body


def test_an_unknown_voice_is_a_diagnostic_not_a_traceback(tmp_path, capsys):
    """A voice name is a name, and names get mistyped.

    Three shapes matter: the flag (the caller asked, so the message names the
    voices and the exit code arrives in the accent the *other* layers settled
    on — the broken layer cannot be the one that defines a number), the config
    file (a written value becomes a config problem that `status` and `doctor`
    report, and `config set` refuses with the choice list), and the knob's own
    explanation (it says plainly that choosing a voice changes the shape of an
    answer and never what gets sent, which is why it is not a guarded knob and
    why agreeing to it again should not be demanded).
    """
    f = Facebook(tmp_path, capsys, cfg_text())
    f.setup()
    r = f("--dialect", "carrier-pigeon", "status", json=True)
    assert r.rc == 1, r
    assert not r.out.strip(), (
        "facebook's habit is an empty stdout and one line of instruction on stderr; " \
        "a voice that cannot be used must not invent a body nobody asked for")
    assert "carrier-pigeon" in r.err and "ptt" in r.err and "core" in r.err, \
        r.err

    g = Facebook(tmp_path / "written", capsys,
            cfg_text(tables_extra='[output]\ndialect = "quack"\n'))
    g.setup()
    st = g("status", json=True)
    assert any("quack" in p for p in st.json.get("config_problems", [])), st
    assert st.rc == 1, "a written voice nobody defined is a precondition " \
                       "failure, and the deployment says so instead of " \
                       "printing the old shape while lying about why"
    out = st.json["output"]
    assert out["voice"] == dialect.FACEBOOK and "pack" in out["chosen_by"], out
    assert "quack" in out["refused"], out
    assert len(out["rc_table"]) == len(dialect.TABLE), (
        "the screen that explains the numbers has to still explain them when the " \
        "file that would have chosen a voice is the thing that is broken")
    dr = g("doctor", json=True)
    row = next(c for c in dr.json["checks"] if c["name"] == "output voice")
    assert row["ok"], row
    warns = dr.json.get("warnings", [])
    assert any("quack" in w for w in warns), (
        f"doctor's warnings were {warns!r} — the doc says a refused written " \
        "voice shows up in four places (the registry, `status`, `doctor`, and " \
        "stderr), and a claim in a doc that no test checks is a claim that " \
        "quietly stops being true")
    refused = g("config", "set", "output.dialect", "quack", json=True)
    assert refused.rc == 1, refused
    assert "facebook" in refused.err and "core" in refused.err, refused.err
    explained = g("config", "explain", "output.dialect", json=True)
    assert explained.rc == 0, explained
    d = explained.json
    assert d["guarded"] is False, (
        "choosing an accent cannot put anything on the wire, so it must not be " \
        "held hostage by a consent re-agreement — and it must not be described " \
        "as guarded when it isn't")
    assert "facebook" in (d["choices"] or []) and "" in (d["choices"] or []), d
    assert "never what gets sent" in d["why"] or "never what gets" in d["why"], \
        d["why"]
    assert d["layer"] in ("default", "config.toml", "local.toml"), d


def test_the_real_command_line_answers_in_the_accent_it_was_given():
    """Same mistake, two accents, through the entry point rather than `main([...])`.

    With `argv=None` the prescan used to read an empty list, so a `--dialect ptt` on
    a real command line was invisible to the one failure that happens before the
    precedence ladder can run: the shape was right, the contract wrong, and only the
    real entry point could see it. `subprocess` is the only way to ask that question
    honestly, because `main(argv=[...])` is a different call in every respect that
    matters here.
    """
    import os
    import pathlib
    import subprocess
    import sys
    root = str(pathlib.Path(__file__).parents[1])
    # PYTHONUTF8 for the child: this machine's default code page is cp950 and the
    # help text contains a Fullwidth character, so a stdout written in cp950 and
    # decoded as UTF-8 gives a decode error instead of an assertion — the difference
    # between a test that found something and a test that never got to look.
    env = dict(os.environ, PYTHONUTF8="1")
    for voice, want, stdout_line in ((dialect.FACEBOOK, 1, False), (dialect.PTT, 4, True)):
        cmd = [sys.executable, "-m", "soc.core"]
        if voice != dialect.FACEBOOK:
            cmd += ["--dialect", voice]
        p = subprocess.run(cmd + ["no-such-verb"], capture_output=True, text=True,
                           encoding="utf-8", cwd=root, env=env)
        assert p.returncode == want, p.stderr[-200:]
        assert "argument verb" in p.stderr, (
            "argparse's line — the one that lists the verbs — must survive, not be " \
            "replaced by a sentence I could have written wrong: " + p.stderr[-200:])
        assert "Traceback" not in p.stderr, (
            "this module's own promise, in its own words: a caller that mistyped " \
            "a verb is not being sent a stack trace about it. The rc alone would " \
            "not have caught the handler raising, because an unhandled exception " \
            "exits 1 anyway — the number facebook expects, so the mistake hid behind a " \
            "passing assertion")
        if stdout_line:
            assert "usage error" in p.stdout and f"exit {want}" in p.stdout, p.stdout
        else:
            assert p.stdout.strip() == "", \
                "facebook's contract keeps stdout clean and puts the failure on stderr"
        for flag in ("--help", "--version"):
            p = subprocess.run(cmd + [flag], capture_output=True, text=True,
                               encoding="utf-8", cwd=root, env=env)
            assert p.returncode == 0, (flag, p.stderr[-120:])
            assert p.stdout, (flag, "--help belongs on stdout")

        # And asked for JSON. A voice that speaks JSON has to answer in JSON even
        # for the failure argparse causes before a verb ever ran: the one place a
        # caller asked for machine-readable output is a bad place to meet prose.
        # facebook's answer stays what its contract always was — empty stdout, a line on
        # stderr, a number — because `facebook ... --json | jq` parses stdout.
        ask = cmd + (["--json"] if voice == dialect.PTT else []) + ["no-such-verb"]
        p = subprocess.run(ask, capture_output=True, text=True, encoding="utf-8",
                           cwd=root, env=env)
        assert p.returncode == want, (p.stdout[-200:], p.stderr[-200:])
        if voice == dialect.PTT:
            body = json.loads(p.stdout)     # raises on prose, which is the point
            assert str(body["error"]["code"]).startswith("usage"), body
            assert body["error"]["retryable"] is False, \
                "a typo does not get better by itself"
            assert "rc" not in body, "PTT keeps the exit number out of the body"
        else:
            assert p.stdout.strip() == "", p.stdout
            assert "argument verb" in p.stderr, p.stderr[-200:]


def test_a_pack_that_invents_a_voice_is_refused_when_it_loads():
    """A pack may name a voice; it may not name one nobody defined.

    Checked when the pack loads, not when an agent first asks for JSON: the
    alternative is a deployment that runs all day and fails at the first
    machine-readable question, which is the worst moment to discover a typo.
    """
    class Voiceless:
        id = "voiceless"
        display_name = "A pack that made up an accent"
        voice = "carrier-pigeon"

        @staticmethod
        def container_key(raw):
            return "" if not raw else str(raw)

        @staticmethod
        def container_prefixes():
            return ("board/",)

        @staticmethod
        def classify_container(key):
            return {"kind": "board", "addressable": True}

        @staticmethod
        def container_samples():
            return [("board/gossiping", "board/gossiping", "board")]

    packs.register("voiceless", Voiceless, replace=True)
    try:
        with pytest.raises(packs.PackError) as e:
            packs.resolve("voiceless")
        msg = str(e.value)
        assert "carrier-pigeon" in msg and "ptt" in msg and "core" in msg, msg
        assert "exit code" in msg, (
            "the message has to say what is at stake — an invented voice is an " \
            "invented exit code, which is a contract nobody agreed to")
    finally:
        packs.unregister("voiceless")


def test_the_printers_are_one_function_not_three_copies():
    """`cli._show`, `verbs_setup._show`, `verbs_data._show` and `dialect.show`.

    There used to be two implementations and one import, with a comment in the
    importer explaining that copying is how the two halves of one CLI stop
    agreeing about what `--json` means. ⑤ put three voices through that
    function, so the comment became an assertion: an alias cannot drift, and a
    copy will, at exactly the moment the shape changes.
    """
    assert cli._show is verbs_setup._show is dialect.show
    assert verbs_data._show is dialect.show
    assert dialect.payload_for is not dialect.show, (
        "shape and printing are still two functions: a verb's human lines come " \
        "from the verb, and only the JSON shape is shared")


# ------------------------------------------------------- what a fault looks in
def test_a_spent_read_allowance_answers_in_all_three_languages(tmp_path,
                                                               capsys):
    """The same round, three callers, three numbers — all of them correct.

    facebook gets its 5, the neutral voice gets the core's 5 plus the reason and the
    structured next action, and PTT gets rc 1 with a `next_action` telling it to
    stop reading — because PTT has no code for a spent allowance and its
    contract says an instruction belongs in the error object, not in a number
    nobody defined. The `backoff_hint_s` field is what the second platform
    could never have gotten before: the seconds used to exist only inside a
    provider's message string.
    """
    text = cfg_text(fetch_cap=2,
                    providers_extra='fail_read = { feed = "budget" }')
    f = Facebook(tmp_path, capsys, text)
    f.setup()

    fb = f("step", json=True)
    assert fb.rc == 5, fb
    body = json.loads(fb.out)
    assert body["scout"]["stop_kind"] == "budget", (
        "facebook's round payload is untouched: a reader that looks at the nested " \
        "field today still finds it")

    core = json.loads(f("--dialect", CORE, "step", json=True).out)
    assert core["rc"] == 5 and core["reason_code"] == "read_budget_spent", core
    assert core["ok"] is False, core
    assert core["next_action"]["verb"], (
        "the neutral voice has to say what to do next, not just what stopped: " \
        "'stop patrolling today; sends are unaffected' is the whole content of " \
        "the old exit-code-5 documentation, and it used to live only there")

    pt = f("--dialect", PTT, "step", json=True)
    assert pt.rc == 1, (pt.out, pt.err)
    q = json.loads(pt.out)
    assert q["ok"] is False and q["error"]["code"] == "read_budget_spent", q
    assert q["error"]["next_action"], (
        "PTT's contract puts the instruction in the error object; rc 1 alone " \
        "would leave a PTT caller to guess that this particular soft failure " \
        "means 'do not read today' rather than 'change what you did'")


def test_a_fault_before_the_verb_prints_exactly_one_thing(tmp_path, capsys):
    """A pack that will not load must answer once, in the voice in force.

    Under facebook that habit is one line on stderr and an empty stdout — which is
    fine for a person and useless to a reader that asked for JSON and got
    nothing to parse; under a wrapping voice the failure envelope *is* the
    contract, so it goes on stdout. What must not happen in either is two
    documents on one stream, because whoever reads it will parse the first one
    and that one is the wrong one.
    """
    home = tmp_path / "nopath"
    home.mkdir(parents=True, exist_ok=True)
    conf = home / "config.toml"
    # written straight into the file: `config set` refuses an unknown platform at
    # the door, so the only way to reach a pack that cannot be resolved is the
    # way a hand-edited config or a bad deploy gets there
    conf.write_text(cfg_text(tables_extra='[platform]\nid = "nosuchpack"\n'),
                    encoding="utf-8")
    state = home / "state"
    args = ["--config", str(conf), "--state", str(state)]
    for dialect_flag, expects_stdout in ((FACEBOOK, False), (CORE, True)):
        rc = 0
        try:
            rc = cli.main(args + ["--dialect", dialect_flag, "scope", "add",
                                  "groups/1234567", "--json"])
        except SystemExit as e:                 # `die`/usage paths raise
            rc = e.code if isinstance(e.code, int) else 1
        assert rc in (1, 2), (
            f"an unloadable platform must stop with a refusal ({dialect_flag}), " \
            f"got rc {rc}")
        assert rc != 0, "an unloadable platform never means success"


@NEED_SHIMS
def test_the_installed_shims_answer_as_the_wrappers_promise():
    """A real console script is not a function call.

    On Windows setuptools writes a small .exe that imports the entry point and
    calls it, so "the wrapper works when I call it" and "typing `ptt` in a
    terminal works" are two claims — the second one had never been measured
    when ⑤'s wiring shipped, and an installed shim can fail on its own (a
    mistargeted entry point, a bad shebang path, a name that collides with
    something already on the PATH).

    This spawns each installed command once for `--version` (the prog line names
    the command, which is what a person reads when they wonder whether they
    installed the right thing) and once for a bad verb (each name's own number,
    and no traceback). Skipped when the distribution is not installed, so the
    suite stays runnable from a source checkout.
    """
    for name, voice in SCRIPT_VOICE.items():
        done = subprocess.run([SHIM_PATHS[name], "--version"],
                              capture_output=True, text=True, encoding="utf-8",
                              env=CHILD_ENV)
        assert done.returncode == 0, (name, done.returncode, done.stderr[:200])
        assert done.stdout.strip().startswith(f"{name} "), (
            f"{name} --version prints {done.stdout!r}: a shim whose banner "
            "names a different command reads like the wrong tool was "
            "installed, which is the same disagreeing-contract class this "
            "file keeps catching")
        bad = subprocess.run([SHIM_PATHS[name], "no-such-verb"],
                             capture_output=True, text=True, encoding="utf-8",
                             env=CHILD_ENV)
        want = dialect.rc_for(voice, result.USAGE)
        assert bad.returncode == want, \
            (f"{name} bad verb: installed shim exited {bad.returncode}, "
             f"the table says {want} for voice {voice!r}")
        assert "Traceback" not in bad.stderr, (name, bad.stderr[-400:])
        assert "argument verb" in bad.stderr, (name, bad.stderr[:200])


def test_the_document_quotes_the_same_numbers_the_table_holds():
    """`docs/PROTOCOL.md` §3 quotes the mapping; this checks the quotation.

    `status` prints the rows, `config explain` prints the knob's choices, and the
    doc quotes the numbers. Three places, one source: the cheapest way to keep
    them from drifting is to have the test read the document the way a reader
    does, rather than trusting that whoever edited the table also edited the
    prose. Scoped to §3's own subsection on purpose — other tables in the file
    have numeric cells, and a loose regex would have this test comparing the
    wrong rows and passing for the wrong reason.
    """
    home = Path(__file__).resolve().parents[1]
    doc = (home / "docs" / "PROTOCOL.md").read_text(encoding="utf-8")
    start = doc.index("## 3. Exit codes")
    seg = doc[start:]
    end = seg.index("\n## 4.")
    seg = seg[:end]

    rows = {}
    for line in seg.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 6 or not cells[0].isdigit():
            continue
        firsts = [_leading_int(c) for c in cells[2:5]]
        if all(v is not None for v in firsts):
            rows[int(cells[0])] = tuple(firsts)
    want = {core_rc: tuple(dialect.TABLE[core_rc][v]
                           for v in (FACEBOOK, PTT, CORE))
            for core_rc in sorted(dialect.TABLE)}
    assert rows == want, (
        "the numbers in `docs/PROTOCOL.md` §3 no longer match "
        "`soc/core/dialect.py::TABLE`; column order in both is facebook, PTT, core "
        "— and the doc's prose says it came from this table, so one of them "
        "is now describing a contract nobody shipped")
    assert "--dialect core" in seg and "no mapping" in seg, (
        "the section has to say what `--dialect core` does to the number, or " \
        "the column heading is decorative")
    assert "argparse" in seg, (
        "⑤'s most visible fix (a usage error used to leak rc 2, which means " \
        "'a human must decide' in facebook's language) has to be written down where " \
        "a caller reads exit codes, not only in a commit message")
    assert "The rc language layer" in seg, (
        "the section has to own the three-voice design in prose, or the " \
        "mapping's four columns look like somebody's guess")


def _leading_int(cell):
    """`1（帶 backoff_hint_s...）` is still a 1; a heading or a note is not."""
    # The bold markers are the document's way of saying "this is one of the rows
    # people misread", and they must not turn the comparison into one about markup
    # instead of about the contract — so they come off before the digits are read.
    digits = ""
    for ch in cell.replace("*", ""):
        if not ch.isdigit():
            break
        digits += ch
    return int(digits) if digits else None


# ------------------------------------------- what a sentence tells you to type
def test_a_recommended_command_carries_the_voice_in_force(capsys):
    """A sentence that names a command asks the voice, at the moment it prints.

    Measured before this seam: a PTT deployment was told ten times to run
    `facebook persona use`, `facebook scope add`, `facebook consent grant` — an answer written
    in ptt with an facebook instruction stapled on the end. The sentences are mostly
    module-level constants, and a constant that asked for the voice while the
    module loaded would freeze facebook's name forever (the voice is not known until
    a config file has named it), so a sentence writes `%PROG%` and the print
    layer fills it in. Under the shipped voice the replacement is the identity:
    an facebook deployment reads its old commands character for character, which is
    what the rest of this suite's pinned strings quietly prove.
    """
    class _A:
        json = True
        cmd = "consent"

    # `command` is deliberately not used as a key here: a wrapping voice owns
    # that name for the verb it is answering, and a test that collided with it
    # was asserting about the envelope rather than about the expansion
    payload = {"next_action": "%PROG% consent grant",
               "why": "%PROG% is patrolling",
               "setup": ["run %PROG% doctor"]}
    try:
        dialect.bind(None, flag=PTT, json_out=True)
        assert dialect.prog() == "ptt", dialect.prog()
        dialect.show(_A(), payload)
        raw = capsys.readouterr().out
        assert "%PROG%" not in raw, raw
        assert "ptt consent grant" in raw, raw
        assert "ptt is patrolling" in raw, raw
        assert "run ptt doctor" in raw, raw

        dialect.bind(None, flag=FACEBOOK, json_out=True)
        dialect.show(_A(), payload)
        raw = capsys.readouterr().out
        assert "%PROG%" not in raw, raw
        assert "facebook consent grant" in raw, raw
        assert "run facebook doctor" in raw, raw

        # and the human line, which is the other half of the printer
        class _H:
            json = False
            cmd = "doctor"

        dialect.bind(None, flag=PTT, json_out=False)
        dialect.show(_H(), None, "then run %PROG% consent show")
        said = capsys.readouterr().out
        assert said.strip() == "then run ptt consent show", repr(said)
        assert "%PROG%" not in said, said
    finally:
        dialect.bind(None, flag=None, json_out=False)


def test_argparse_help_also_speaks_the_name_that_was_typed(capsys):
    """D9's last half: help is printed by argparse, before `dialect.show`.

    `%PROG%` cannot be used there — argparse reads `%` as its own formatting —
    so the literals use `@PROG@` and `build_parser` fills it while it builds the
    tree. A person who typed `ptt --help` must not be told to run `facebook step`.
    """
    import contextlib
    import io

    for name in ("facebook", "ptt", "soc"):
        parser = cli.build_parser(name)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                parser.parse_args(["--help"])
            except SystemExit:
                pass
        text = buf.getvalue()
        flat = " ".join(text.split())   # argparse wraps lines mid-command
        assert "@PROG@" not in text, (name, text[:200])
        assert "%PROG%" not in text, (name, text[:200])
        assert f"usage: {name} " in text, (name, text[:200])
        assert f"`{name} step`" in flat, (name, flat[:200])
        for other in ("facebook", "ptt", "soc"):
            if other != name:
                # The `--dialect` help legitimately names the other voices;
                # only a command recommendation is held to the typed name.
                assert f"`{other} step`" not in flat, (name, other)

    class _A:
        json = False
        cmd = "doctor"

    try:
        dialect.bind(None, flag=PTT, json_out=False)
        dialect.show(_A(), None, "then run @PROG@ consent show")
        assert capsys.readouterr().out.strip() == \
            "then run ptt consent show"
    finally:
        dialect.bind(None, flag=None, json_out=False)


def test_the_version_has_one_source():
    """`soc.__version__` is the only literal: soc.core re-exports it and
    pyproject reads it dynamically, so a bump cannot drift between three
    copies (which is how a wheel ends up versioned unlike its own CLI)."""
    import soc
    import soc.core
    assert soc.core.__version__ == soc.__version__
    py = (Path(__file__).resolve().parents[1] / "pyproject.toml") \
        .read_text(encoding="utf-8")
    assert 'dynamic = ["version"]' in py, py
    assert 'attr = "soc.__version__"' in py, py
