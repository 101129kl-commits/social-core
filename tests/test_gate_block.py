"""M0.2 ④ — the gate has three answers, and only the pack may give the third.

Before this step the gate had two: `tier` (send it, tell the operator afterwards)
and `hold` (wait for a human). The interesting fact is that one of those words was
doing two jobs. `hold` meant "the operator is nervous" — a first-seen author, a
sensitive word, a draft that runs long, all of them a *preference* that a
`[[rule]]` with `gate = "tier"` may overrule, which is exactly what the rules
engine is for. But the same word also had to carry "the site will not accept this
text", which is not a preference — and there was nowhere to say it. PTT's
42-Big5-byte push limit, a board's required `[類別]` prefix, a push that duplicates
one already sent today: with no home, that knowledge went where knowledge goes
when there is no place for it, into `data/sensitive_words.txt`, into prose in an
agent's skill file, into the agent's own arithmetic — and came back as a
`needs_human` reason phrased like a mood ("topic 高風險", "已讀 66+ 比例異常"), which
the operator could not act on and the writer could not satisfy.

The incident that puts a price on the difference is in ptt-skill's own ledger:
2026-08-02, twelve pushes accepted at preview and rejected on submit with `code 4`,
one of them already counted in that day's budget, and at 23:47:51 an edit that
deleted the old text before adding the new one, leaving the user with neither
version. The agent had counted the bytes, seen the result, and pushed anyway.
Nothing in the system knew that 42 bytes belongs to a *push*, or that "the API
accepted it" and "the post exists" are different claims.

So `block` is not a stricter `hold`. It is a different kind of statement, with a
different author:

    hold   an operator's brake      a rule may cancel it   (semantics unchanged)
    block  the platform's physics   a rule cannot          (contributed by the pack)

Most of these checks are end-to-end, because what has to be true is not what
`gate.evaluate()` returns but what a person finds the next morning: does `pending`
list the draft, does the reason say what the site asked for, does `--force` leave a
trace, does the stranger's post still exist, and did we avoid spending a send
attempt. That last one is the honest measure of a refusal — **a block is the
cheapest write this system can make**: one SQLite row, instead of a browser start,
an upload, a read-back and a real attempt against an account that has been pushing
that board for three weeks. A refusal is not the failure mode. A *silent* one is,
and every reason here is stored, printed, traceable, and mirrored into the log.

Two silent failures this step turned up on the way, both fixed and both documented
as fixes rather than presented as discoveries: `[[rule]] then = { gate =
"approval" }`, the spelling the shipped `config.toml` has always used, meant
**auto-send**, because the gate recognised only the string `hold` and treated
everything else as tier; and a `[[rule]]` naming a typo'd atom simply never fired,
which is a policy that reads as applied.
"""

import json
from pathlib import Path

import pytest
from conftest import Fb2, cfg_text

from soc.core import atoms, config as cfg_mod, gate as gate_mod, knobs, packs
from soc.core import rules as rules_mod
from soc.platforms import facebook as fb_pack
from soc.core.rules import Ctx

# A text this pack will not take and the fixture platform would: 26 characters
# against a declared 24. Long enough to trip the limit, short enough to stay
# inside `[gate] max_auto_len` (40) and `[gate] max_draft_len` (60), so the only
# new thing in the reasons is the platform's own refusal — nothing else to blame.
OVER = "這週六見面記得要帶水果來給大家吃喔謝謝大家還沒有帶過"
UNDER = "週六見，記得帶水果"
# four hashtags: an error-severity blocker in the text pipeline, used here to put a
# second reason for waiting-for-a-human on screen (M0's `pipeline_reject` path)
BAD_PIPELINE = "週六見喔 #水果 #冰 #飲料 #甜點"
LIMIT = 24


def _ctx(text, kind="", event=None, container=None, hits=(), notable=""):
    """The ctx the gate would build, made by hand: for the checks that are about
    one atom's arithmetic rather than about a whole round."""
    return Ctx(event=event or {}, draft_text=text, container=container,
               notable_status=notable, sensitive_hits=list(hits),
               first_seen_author=False, words=[], action_kind=kind)


# ------------------------------------------------------------------ the pack
# The strict pack is Facebook plus one hard rule Facebook itself does not have.
# Borrowing the real pack's grammar is not a shortcut around the point, it *is* the
# point: a pack's rules are data it declares, on top of a grammar it already has,
# and everything upstream — scope, ingest, the guard, the humanizer, the pacing —
# goes on working untouched. That is what "the answer changes without touching the
# engine" has to look like, and it is what the PTT pack will do in M1 with its own
# grammar and its 42 Big5 bytes.
class StrictPack(fb_pack.Pack):
    id = "strict"
    display_name = "Facebook with one strict site rule (M0.2 ④ fixture)"

    @staticmethod
    def text_limits():
        # A limit belongs to the *act*. `_kind_for()` hands the gate
        # `group_comment`, and the `comment` row covers it, because a Group
        # comment is a comment: the resolution goes through
        # providers.base.WRITE_PURPOSE instead of a pack enumerating the core's
        # verb spellings. `reply` is listed separately because answering a comment
        # is a different act with its own number on a real platform, and the
        # `default` row covers whatever act comes next — a limit table without a
        # default is a table with a hole in it, and holes in limits are where
        # 42-byte surprises live.
        return {"comment": {"max_chars": LIMIT},
                "reply": {"max_chars": LIMIT},
                "post": {"max_chars": LIMIT},
                "default": {"max_chars": 10_000}}

    @staticmethod
    def gate_atoms():
        # A rule that is not a size limit, declared as data plus a check, so the
        # registry has to prove it can hold more than byte tables. It never fires
        # in these tests (`check` returns False), which is itself a check: an atom
        # that abstains stays out of the reasons instead of describing its way
        # into them.
        return [{"id": "reply_duplicates_today",
                 "why": "this board already got a push from us today, and a "
                        "second one is the kind of thing a human notices",
                 "tier": "block",
                 "check": lambda ctx: False,
                 "fix": "one push per board per day: fb2 no this one, or send it "
                        "tomorrow"}]


class Manifest:
    """Throwaway pack manifests: a grammar too small to matter, plus whatever
    rules the check needs. A class rather than nine near-identical ones, because
    the interesting thing about these packs is one attribute at a time."""

    def __new__(cls, pid, limits=None, extra_atoms=None):
        def key(raw):
            s = str(raw or "").strip()
            return s if s.startswith("thing/") else (f"thing/{s}" if s else "")

        ns = {"id": pid, "display_name": f"throwaway pack {pid}",
              "container_key": staticmethod(key),
              "container_prefixes": staticmethod(lambda: ("thing/",)),
              "classify_container": staticmethod(
                  lambda k: {"kind": "thing",
                             "addressable": str(k or "").startswith("thing/")}),
              "container_samples": staticmethod(
                  lambda: (("", ""), ("plain", "thing/plain"),
                           ("thing/plain", "thing/plain")))}
        if limits is not None:
            ns["text_limits"] = staticmethod(lambda d=dict(limits): d)
        if extra_atoms is not None:
            ns["gate_atoms"] = staticmethod(lambda a=list(extra_atoms): a)
        return type(f"Pack_{pid}", (), ns)()


def _deploy(tmp_path, name, limits=None, extra_atoms=None, rules_extra="",
            pack=None, pid=None):
    """A real config file, loaded for real, so a pack gets bound the way a
    deployment binds it — not by poking at a global from a test. The pack id
    defaults to the directory name, which makes the namespaced atom ids
    predictable: assertions can then name `bytes.over_push_limit` instead of
    squinting at a hash."""
    pid = pid or (pack.id if pack else str(name).replace("-", "_"))
    packs.register(pid, pack or Manifest(pid, limits=limits,
                                         extra_atoms=extra_atoms),
                   replace=True)
    home = Path(tmp_path) / str(name)
    home.mkdir(parents=True, exist_ok=True)
    conf = home / "config.toml"
    conf.write_text(cfg_text(tables_extra=f'[platform]\nid = "{pid}"\n'
                                         + rules_extra), encoding="utf-8")
    cfg = cfg_mod.load(config=str(conf), state=str(home / "state"))
    assert cfg.platform == pid and packs.active_id() == pid, \
        (cfg.platform, packs.active_id(), pid)
    return cfg


def _strict(tmp_path, capsys, gate_extra="", rules_extra="", sub=""):
    """A real deployment on the strict pack: same providers, same fixtures, one
    platform rule more. The pack is registered here rather than in a fixture
    because the check *is* the deployment: a platform rule has to be seen working
    end to end, through `scope add`, the humanizer, the gate and the queue."""
    packs.register("strict", StrictPack(), replace=True)
    f = Fb2(tmp_path / sub if sub else tmp_path, capsys, cfg_text(
        gate_extra="hold_first_seen_author = false\n" + gate_extra,
        rules_extra=rules_extra,
        tables_extra='[platform]\nid = "strict"\n'))
    f.setup()
    return f


def _block_atom(name):
    """A block atom's registered name: `<pack>.over_<act>_limit`.

    Which act it names is decided by the thread the fixtures happened to offer —
    one of them is an answer to a comment, which the core routes as
    `reply_comment`, and the pack declared its number for `reply` as well as for
    `comment`. Asserting on the exact act here would be asserting which fixture row
    came first; the claim worth testing is that a pack-contributed, namespaced,
    act-scoped limit spoke, and that the number in the fix is the pack's number.
    """
    return (isinstance(name, str) and name.startswith("strict.over_")
            and name.endswith("_limit"))


def _status(f):
    """`fb2 status --json`'s payload, whatever the rc. A deployment with a config
    problem answers rc 1 by design (PROTOCOL §3: rc 1 is a configuration or
    precondition fault), so a test that *put* the problem there on purpose has to
    read the payload instead of demanding a healthy rc — and the payload is exactly
    what an operator is told to look at when rc comes back 1, which is the surface
    these checks are about.
    """
    r = f("status", json=True)
    assert r.rc in (0, 1), r
    return r.json


def _round(f):
    assert f.round().rc == 0, f
    return [t for t in f.tasks() if t["order_kind"] == "triage"]


def _answer(f, tri, text):
    """Verdict one thread, hand the writer our text, report what the pipeline made
    of it. `None` when the policy routed that thread away from the writer: some
    fixture authors are seeded notables, and a confirmed notable never gets an
    auto reply whatever the model predicted — so a test that assumed every triage
    order opens a gen order would be asserting that the policy is not working."""
    r = f.answer(tri["order_id"], verdict="ai_auto", reason="公投話題")
    gen = ((r.json or {}).get("data") or {}).get("gen_order")
    if not gen:
        return None, None
    return f.answer(gen, text=text), gen


def _answer_one(f, text):
    """One text, on the first thread the policy lets the writer answer. The loop is
    not decoration: whether a given triage order opens a gen order is a policy
    answer (a confirmed notable is held for a human whatever the agent predicted),
    and a test that assumed it did would be asserting the policy away instead of
    testing the gate — and failing in a way that looks like the gate's fault.
    """
    for tri in _round(f):
        res, gen = _answer(f, tri, text)
        if res is not None:
            return res, gen
    raise AssertionError(f"no thread the writer may answer: {f.tasks()}")


def _answer_two(f, first, second):
    """Two texts, two different threads, one deployment: the control and the case
    under test, so a difference in outcome cannot be blamed on a different event,
    author or container — which is the only way to show that what stopped the second
    text was the declared limit and nothing else. Threads the policy routes away
    from the writer are skipped rather than answered twice: `answer` on an already
    answered order is a different question, and this helper is not the place that
    gets to decide what it means.
    """
    need, out = [first, second], []
    for tri in _round(f):
        if not need:
            break
        res, gen = _answer(f, tri, need[0])
        if res is None:
            continue
        out.append((res, gen))
        need.pop(0)
    assert len(out) == 2, \
        f"the fixtures should offer two threads the writer may answer: {f.tasks()}"
    return out


# ---------------------------------------------------------------- the tiers
def test_the_gate_has_three_answers_and_only_the_pack_can_give_the_third(live,
                                                                       tmp_path,
                                                                       capsys):
    g = live.status()["gate"]
    assert g["tiers"] == ["tier", "hold", "block"], \
        "three answers, stated in the surface an agent reads before it acts: an " \
        "undocumented tier is a tier nobody can plan around"
    assert set(g["tiers_mean"]) == {"tier", "hold", "block"}
    assert "[[rule]]" in g["tiers_mean"]["hold"] and \
        "no rule can cancel" in g["tiers_mean"]["block"], \
        "the difference this whole step exists for — a rule may cancel one and " \
        "not the other — has to be in the payload an agent reads, not only in a " \
        "doc it may or may not have opened today"

    # fb2's own pack declares no hard rules, so on this deployment nothing can
    # ever give the third answer. Not a failure; the surface says so out loud.
    assert g["block_possible"] is False, g
    assert "no gate atoms" in g["pack_atoms"], g["pack_atoms"]
    d = live("doctor", json=True).json
    assert "gate atoms" in [c["name"] for c in d["checks"]], d["checks"]
    line = next(c for c in d["checks"] if c["name"] == "gate atoms")
    assert line["ok"], line
    assert any("answer 'block'" in w for w in d["warnings"]), d["warnings"]

    f = _strict(tmp_path, capsys)
    g2 = f.status()["gate"]
    assert g2["block_possible"] is True, g2
    assert g2["text_limits"]["comment"]["max_chars"] == LIMIT, g2["text_limits"]
    assert any(a["id"] == "strict.over_comment_limit" and a["tier"] == "block"
               for a in g2["atoms"]), g2["atoms"]
    assert any(a["id"] == "strict.reply_duplicates_today"
               for a in g2["atoms"]), \
        "a declared rule and a generated one appear in the same table, because " \
        "the operator asking 'what stops my sends' should not have to know which " \
        "way the pack author wrote it down"
    line2 = next(c for c in f("doctor", json=True).json["checks"]
                 if c["name"] == "gate atoms")
    assert f"comment={LIMIT} characters" in line2["detail"], line2["detail"]
    assert "strict.reply_duplicates_today" in line2["detail"], line2


def test_text_the_site_will_refuse_is_blocked_and_costs_no_attempt(tmp_path,
                                                                  capsys):
    f = _strict(tmp_path, capsys)
    # one deployment, one kind of event, two texts: the declared limit is the only
    # difference between them, so nothing below can be blamed on anything else
    (short, _g1), (r, gen) = _answer_two(f, UNDER, OVER)
    assert short.rc == 0, short
    assert short.json["data"]["gate"] != "block", \
        "a text inside the declared limit must not be blocked, or the block is " \
        "just a mood wearing a lab coat"

    assert r.rc == 2, r                     # rc 2 = "the writer's problem", not
    #                                            the operator's: the text is wrong
    data = r.json["data"]
    assert data["gate"] == "block", data
    assert len(data["block_atoms"]) == 1 and _block_atom(
        data["block_atoms"][0]), data
    assert "26 characters" in data["fix"] and str(LIMIT) in data["fix"], data
    assert "trim at least 2 characters" in data["fix"], \
        "a refusal that does not say how much to cut is a riddle: the agent on " \
        "the other end of rc 2 has to be able to fix this without guessing"
    assert data["draft_id"], data

    # nothing was lost, and nothing was spent
    row = next(d for d in f.drafts() if d["id"] == data["draft_id"])
    assert row["status"] == "needs_human", row
    assert row["gate"] == "block", row
    assert "block:strict.over_" in (row["reasons"] or "") and \
        "_limit" in (row["reasons"] or ""), row
    ev = dict(next(e for e in f.db().execute(
        "SELECT * FROM events WHERE id=?", (row["event_id"],)).fetchall()))
    assert ev["status"] == "needs_human" and \
        ev["decision"] == "platform_block", \
        "the event stays and it says why — the one thing fb2’s " \
        "gate has always got right, and ④ keeps it: no stranger’s " \
        "post is ever lost to a rule"

    # and nothing was spent. The draft's `action_id` stays NULL because the block
    # path returns before `set_draft(..., action_id=aid)`, which only happens to a
    # text that reached the wire. The actions table links back to drafts through the
    # action payload rather than a column, so an assertion written against a column
    # name would be testing the schema's spelling instead of the gate's promise; the
    # spool check below is what a reader actually cares about.
    #
    # This deliberately makes no claim about the *control* text's send: whether and
    # when a `tier` draft reaches the wire is the queue's and the pacer's business
    # — they own the delay, the window and the caps — so a gate test that insisted a
    # send had happened would be asserting the pacer's timing, which is the claim
    # test_acceptance.py owns. What ④ owns is narrower and absolute: a refused text
    # never becomes an action, and never reaches the platform.
    assert row["action_id"] is None, \
        "the blocked text never became an action at all"
    assert all(s["text"] != OVER for s in f.spool()), \
        "the refused text never reached the wire"

    notes = f.notifications()
    kinds = {n["kind"] for n in notes}
    assert "platform_block" in kinds, \
        "the notification names the platform as the one that said no. `pipeline` " \
        "and `pending` are separate layers, and a digest reader has to be able " \
        "to tell 'the site refused us' from 'we were nervous'"
    note = next(n for n in notes if n["kind"] == "platform_block")
    assert f"fb2 ok {data['draft_id']} --edit" in note["text"] and \
        f"fb2 no {data['draft_id']}" in note["text"], note


def test_a_rule_may_cancel_an_operators_brake_but_not_the_sites_refusal(
        tmp_path, capsys):
    f = _strict(tmp_path, capsys, rules_extra='''
[[rule]]
name = "bless-it-send-anyway"
when = ["author_unknown"]
then = { gate = "tier" }
''')
    (short, _g1), (r, _g2) = _answer_two(f, UNDER, OVER)
    assert short.json["data"]["gate"] == "tier", short.json
    data = r.json["data"]
    assert data["gate"] == "block", \
        "the operator's rule asked for auto-send and the site still refuses the " \
        "text: a rule is a preference, physics is not, and the one thing that " \
        "must not happen is a preference silently outvotes a measurement"
    assert data["rule_hit"] == "bless-it-send-anyway", \
        "the rule still hit — and that it was outvoted is on the record. The " \
        "whole reason `rule_hit` travels on a draft is that an override nobody " \
        "can see is an override nobody chose"
    joined = "; ".join(data["reasons"])
    assert "asked for tier" in joined, joined
    assert any(_block_atom(b) for b in data["block_atoms"]), data
    assert "block:strict.over_" in joined, joined
    assert f.audit("bless-it-send-anyway"), \
        "the outvoted override reaches the append-only log too, not just the " \
        "terminal a person closed an hour later"


def test_a_forced_send_is_recorded_where_a_fortnight_later_someone_reads_it(
        tmp_path, capsys):
    f = _strict(tmp_path, capsys)
    r, _ = _answer_one(f, OVER)
    did = r.json["data"]["draft_id"]
    ok = f("ok", did, "--force", json=True)
    assert ok.rc == 0, ok
    row = next(d for d in f.drafts() if d["id"] == did)
    assert "forced past strict.over_comment_limit" in (row["note"] or ""), row
    assert row["status"] == "queued", row
    assert f.actions(), "the human overruled the site, so the send is queued"
    # approving does not send: the queue and the pacer do, on their own tempo. A
    # test that demanded the wire be busy right after `ok` would be asserting that
    # the pacer does not exist — and the pacer is the thing that keeps us human.
    assert f.spool() == [], "approval hands the action to the queue; it does not " \
                           "send it past the pacer"
    assert f.round().rc == 0, f
    assert f.spool() and f.spool()[0]["text"] == row["text"], f.spool()
    tr = f("trace", f"d{did}", json=True).json
    blob = repr(tr)
    assert "strict.over_comment_limit" in blob, \
        "`fb2 trace d<id>` shows which check was overruled — this is the line " \
        "somebody reads when a board complains and they want to know whether we " \
        "knew, which is the only honest answer to that question"
    assert "forced" in blob.lower(), blob
    appr = [n for n in f.notifications() if n["kind"] == "approved"]
    assert appr and "forced past" in appr[-1]["text"], appr
    assert f.audit("forced_past"), \
        "the override is mirrored into the log, so `fb2 log` can find every send " \
        "a human pushed past a platform rule — the audit question ④ exists to be " \
        "able to answer"


def test_the_platform_is_asked_again_of_the_text_a_human_is_about_to_send(
        tmp_path, capsys):
    f = _strict(tmp_path, capsys)
    r, _ = _answer_one(f, OVER)
    did = r.json["data"]["draft_id"]
    # A human `--edit` can reintroduce a size violation as easily as it can
    # reintroduce a pipeline blocker — and unlike the pipeline, the very next
    # thing here is a real submit against a live account. The old code re-ran the
    # pipeline at approval and stopped, which left the other half of "the site
    # will not take this" unasked at exactly the moment it cost something.
    again = f("ok", did, "--edit", OVER + OVER, json=True)
    assert again.rc == 2, again
    assert "52 characters" in again.json["data"]["fix"], again.json["data"]
    row = next(d for d in f.drafts() if d["id"] == did)
    assert row["status"] == "needs_human" and row["text"] == OVER, \
        "a refused edit must not half-write the draft: the text stays what it " \
        "was, or the refusal and the stored text disagree about what would go out"
    good = f("ok", did, "--edit", UNDER, json=True)
    assert good.rc == 0, good
    row = next(d for d in f.drafts() if d["id"] == did)
    assert "edited by human at approval" in (row["note"] or ""), row
    assert f.round().rc == 0, f
    assert f.spool() and f.spool()[0]["text"] == UNDER, f.spool()


def test_rejecting_a_blocked_draft_puts_the_measurement_in_the_writers_hands(
        tmp_path, capsys):
    f = _strict(tmp_path, capsys)
    r, first_gen = _answer_one(f, OVER)
    did = r.json["data"]["draft_id"]
    # the third option, and the one that was missing on 2026-08-02: a refusal that
    # is a *measurement* can be handed back to the writer, who can meet it
    rej = f("no", did, "--reason", "太長了，這個平台推文上限 24 字", json=True)
    assert rej.rc == 0, rej
    gens = [t for t in f.tasks() if t["order_kind"] == "gen"]
    assert len(gens) == 1, f"reject must reopen, not stack: {gens}"
    assert gens[0]["order_id"] == first_gen, gens
    # the part that makes `fb2 no --reason` worth typing at all: the reopened job,
    # as the writer reads it, carries the measurement — the rule, the number, and
    # what the operator said. A hint that only says "write it differently" sends
    # the writer back to guessing, and guessing is how a byte limit ends up
    # self-reported as 大致符合.
    seen = gens[0]
    blob = json.dumps(seen, ensure_ascii=False)
    assert "24" in blob, seen
    assert "太長" in blob, seen
    assert "24" in (seen.get("prompt") or ""), \
        "it has to be in the prompt the model is handed, not only in a field an " \
        "operator might open"
    payload = f.db().execute("SELECT payload_json, style_hint FROM work_orders "
                             "WHERE id=?", (first_gen,)).fetchone()
    assert "24" in payload["style_hint"] and "24" in payload["payload_json"], \
        "the hint and the payload both carry it: `tasks` shows the number, and " \
        "so does the order row itself, because the same fact stated in two places " \
        "with two lifetimes is how this repo catches its own drift"


def test_the_pending_verb_lists_everything_awaiting_a_human(tmp_path, capsys):
    f = _strict(tmp_path, capsys)
    r, _ = _answer_one(f, OVER)
    rows = f.pending()
    assert rows, "a draft nobody can list is a draft nobody will approve, and a " \
                 "system that never discards an answer can still lose one by " \
                 "never showing it"
    mine = next(p for p in rows if p["draft_id"] == r.json["data"]["draft_id"])
    assert mine["status"] == "needs_human" and mine["gate"] == "block", mine
    assert mine["blocked"] is True and all(_block_atom(b)
                                          for b in mine["block_atoms"]) \
        and mine["block_atoms"], mine
    assert str(LIMIT) in mine["block_fix"], mine

    # the same verb also covers the reason that existed before this step — a draft
    # the text pipeline refused — which used to be invisible here. The hole is
    # older than `block`; fixing it only for the new tier would have meant fixing
    # the part a test happened to be looking at.
    f2 = _strict(tmp_path, capsys, sub="pipeline")
    bad, _ = _answer_one(f2, BAD_PIPELINE)
    assert bad.rc == 2, bad
    assert "hashtag" in str(bad.json["data"]["reasons"]), bad.json["data"]
    rows2 = f2.pending()
    assert any(p["status"] == "needs_human" and not p["blocked"]
               for p in rows2), rows2
    txt = f2("pending").out
    assert "needs_human" in txt and "gate:" in txt, txt
    assert "the platform refuses this text as written" not in txt, \
        "the platform line appears only for a platform refusal, or the two kinds " \
        "of no get read as one again"


def test_allow_block_override_false_makes_the_sites_rule_absolute(tmp_path,
                                                                 capsys):
    f = _strict(tmp_path / "abs", capsys, gate_extra="allow_block_override = "
                                                    "false\n")
    r, _ = _answer_one(f, OVER)
    did = r.json["data"]["draft_id"]
    ok = f("ok", did, "--force", json=True)
    assert ok.rc == 2, ok
    assert "allow_block_override" in ok.json["msg"], ok.json
    assert "config explain" in (ok.json["data"].get("hint") or ok.json["msg"]), \
        "the four-part convention every refusal in this repo carries: what it " \
        "does, why it is risky, where to read it, how to change it on purpose"
    row = next(d for d in f.drafts() if d["id"] == did)
    assert row["status"] == "needs_human", \
        "an absolute rule still does not discard the answer: a human rewrites it " \
        "or rejects it, but the stranger's post is not lost, and the event keeps " \
        "its reason"
    assert f.spool() == []
    ex = f("config", "explain", "gate.allow_block_override", json=True)
    assert ex.rc == 0, ex
    d = ex.json
    assert d["guarded"] is True and d["default"] is True and d["value"] is False, \
        d
    assert "fb2 ok" in d["why"] and "pack" in d["why"], d["why"]
    assert "config set gate.allow_block_override" in d["set_command"], d
    text = f("config", "explain", "gate.allow_block_override").out
    assert "what it does" in text and "--force" in text, text
    spec = knobs.TABLE["gate"]["allow_block_override"]
    assert spec["guarded"] is True, "it decides what may go out at all, so it " \
                                   "is a change of principle, not a value"
    assert knobs.default_of("gate", "allow_block_override") is True, \
        "the registry's default and the runtime's DEFAULT_GATE must be the same " \
        "number, or `config list` prints a value the engine never uses"


# ------------------------------------------------------------------- the math
def test_byte_limits_are_measured_in_the_units_the_platform_states(tmp_path):
    cfg = _deploy(tmp_path, "bytes", limits={
        "push": {"max_bytes": 42, "encoding": "big5"},
        "default": {"max_chars": 500}})
    text = "週六見面記得帶水果來喔謝謝大家還有記得要帶冰的回來"
    _h, blocks, cant = atoms.pack_findings(_ctx(text, kind="push"))
    assert cant == [], cant
    assert [b["atom"] for b in blocks] == ["bytes.over_push_limit"], blocks
    fix = blocks[0]["fix"]
    # 25 Chinese characters, two bytes each in Big5: 50 measured against a
    # declared 42.
    assert "50 big5 bytes" in fix and "42" in fix, fix
    # Big5 costs two bytes per Chinese character, and the fix line works that out
    # from the codec itself rather than from a table somebody has to maintain: an
    # operator trimming Chinese needs to know how many *characters* to cut, which
    # is the unit they are actually holding in their hands.
    assert "4 Chinese characters in big5" in fix, fix
    assert "trim at least 8 bytes" in fix, fix
    _h2, b2, _c2 = atoms.pack_findings(_ctx(text, kind="group_comment"))
    assert [b["atom"] for b in b2] == [], \
        "the same text asked about as a comment is not judged by a push's limit: " \
        "42 bytes is a property of the act, and a limit that leaks across acts " \
        "is how a PTT rule would start blocking Facebook comments"
    _h3, b3, _c3 = atoms.pack_findings(_ctx("甲" * 600, kind="money"))
    assert [b["atom"] for b in b3] == ["bytes.over_default_limit"], \
        "an act nobody listed is still measured, by the `default` row"


def test_a_check_that_cannot_run_is_a_hold_never_a_green_light(tmp_path):
    cfg = _deploy(tmp_path, "codec", limits={
        "push": {"max_bytes": 42, "encoding": "not-a-real-codec-xyz"}})
    _h, blocks, cant = atoms.pack_findings(_ctx("週六見", kind="push"))
    assert blocks == [], \
        "an atom that cannot measure must not report a violation it did not " \
        "measure — and must not report a pass either"
    assert cant and "not-a-real-codec-xyz" in cant[0], cant
    bad, warns = atoms.problems(cfg)
    assert not bad, bad
    assert any("codec" in w for w in warns), warns
    res = gate_mod.apply_platform(_ctx("週六見", kind="push"),
                                  gate_mod.GateResult(gate="tier"), cfg)
    assert res.gate == "hold", res
    assert any("could not run" in r for r in res.reasons), res.reasons
    assert cfg.warnings() and any("codec" in w for w in cfg.warnings()), \
        "`status` prints config warnings every round, so a limit that quietly " \
        "stopped being enforceable shows up as a thing rather than as an absence " \
        "— the bug class this repo keeps meeting"


def test_a_pack_atom_that_crashes_is_a_hold_not_a_silence(tmp_path):
    cfg = _deploy(tmp_path, "crash", extra_atoms=[{
        "id": "always_throws",
        "why": "a pack atom that raises on one oddball text",
        "tier": "block",
        "check": lambda ctx: 1 / 0}])
    res = gate_mod.apply_platform(_ctx("anything at all", kind="comment"),
                                  gate_mod.GateResult(gate="tier"), cfg)
    assert res.gate == "hold", res
    assert res.block_atoms == [], \
        "a crash is not the platform's rule firing: reading it as one would let " \
        "a typo in a pack block every send on that platform, which is the same " \
        "shape as the bug but in the opposite direction"
    assert any("could not run" in r for r in res.reasons), res.reasons
    rule = cfg_mod.Rule(when=["crash.always_throws"], then={"gate": "tier"},
                        name="crasher")
    ctx = _ctx("text", kind="comment", hits=["公投"])
    name, then = rules_mod.evaluate([rule], ctx)
    assert name == "", "a condition that could not be tested must not open the " \
                       "gate: a rule that fires on an unchecked condition is a " \
                       "rule that fires by accident, and the operator who wrote " \
                       "it meant it as a brake"
    assert ctx.extra.get("atom_unavailable"), \
        "and the operator is told why their rule stopped applying, instead of " \
        "having to diff config against mood"


# ---------------------------------------------------------------- the lists
def test_the_registry_is_the_only_thing_that_knows_a_rules_atoms(tmp_path,
                                                                capsys):
    # a typo'd atom used to be invisible: the rule just never fired. That is the
    # worst failure this component can have, because a rule that never fires reads
    # exactly like a policy that is applied.
    f = _strict(tmp_path, capsys, rules_extra='''
[[rule]]
name = "typo-atom"
when = ["author_notabe"]
then = { gate = "hold" }
''')
    problems = _status(f)["config_problems"]
    assert any("author_notabe" in p for p in problems), problems
    assert any("author_notable" in p for p in problems), \
        "the message has to name the near miss: 'unknown atom' on its own is a " \
        "message that ends in a grep"
    doc = f("doctor", json=True).json
    assert any("author_notabe" in p for p in doc["problems"]), doc["problems"]

    # the fourth-list test. This module used to keep its own copy of the atom set;
    # the day a pack could contribute atoms, that copy would have started calling a
    # working rule a typo.
    text = Path(cfg_mod.__file__).read_text(encoding="utf-8")
    assert "RULE_ATOMS" not in text, \
        "the constant is gone on purpose; if it comes back, so does the drift " \
        "between what the gate can evaluate and what the config thinks exists"

    cfg = _deploy(tmp_path, "pack_atom_rule", pack=StrictPack(),
                  rules_extra='''
[[rule]]
name = "measured-by-the-pack"
when = ["strict.over_comment_limit"]
then = { notify = true }
''')
    assert cfg.problems() == [], cfg.problems()
    assert "strict.over_comment_limit" in atoms.known_ids(), \
        "a pack's atoms become legal rule conditions the moment the pack exists, " \
        "with no change anywhere in the rule engine — which is the part that " \
        "makes ④ worth more than a third if-statement"
    assert atoms.check("strict.over_comment_limit", _ctx(OVER,
                                                         kind="group_comment"))
    assert not atoms.check("strict.over_comment_limit", _ctx(UNDER,
                                                             kind="comment"))


def test_the_vocabulary_of_a_rule_its_bounds_and_its_synonyms(tmp_path,
                                                              capsys):
    # `gate = "approval"`: the spelling the shipped config.toml has always used,
    # and until this step it meant auto-send.
    f = _strict(tmp_path, capsys, rules_extra='''
[[rule]]
name = "approval-means-hold"
when = ["author_unknown"]
then = { gate = "approval" }
''')
    short, _ = _answer_one(f, UNDER)
    assert short.json["data"]["gate"] == "hold", \
        "`approval` now means hold. That is a behaviour change for anyone whose " \
        "config copied the shipped example — and in the safe direction: they " \
        "asked for a human and used to get an answer sent anyway"

    bad = _strict(tmp_path, capsys, sub="blockrule", rules_extra='''
[[rule]]
name = "rule-cannot-invent-physics"
when = ["author_unknown"]
then = { gate = "block" }
''')
    probs = _status(bad)["config_problems"]
    assert any("block" in p and "pack" in p for p in probs), probs
    weird = _strict(tmp_path, capsys, sub="weirdrule", rules_extra='''
[[rule]]
name = "unreadable-value"
when = ["author_unknown"]
then = { gate = "maybe" }
''')
    assert any("maybe" in p and "tier" in p
               for p in _status(weird)["config_problems"]), \
        "an unrecognised value used to fall through to tier in silence; now it " \
        "is a config problem that names the legal spellings"


# ------------------------------------------------------ the pack's own honesty
def test_a_pack_that_ships_atoms_the_registry_cannot_hold_is_refused(tmp_path):
    def _refuses(limits=None, extra_atoms=None, as_id="rejectme", want=""):
        packs.register(as_id, Manifest(as_id, limits=limits,
                                       extra_atoms=extra_atoms), replace=True)
        try:
            with pytest.raises(packs.PackError) as e:
                packs.resolve(as_id)
            assert want in str(e.value), str(e.value)
        finally:
            packs.unregister(as_id)

    _refuses(extra_atoms=[{"id": "has.a.dot", "why": "x",
                           "check": lambda ctx: True}],
             want="must not contain a dot")
    _refuses(extra_atoms=[{"id": "draft_long", "why": "x",
                           "check": lambda ctx: True}],
             want="collides with a core atom")
    _refuses(extra_atoms=[{"id": "bad_tier", "why": "x", "tier": "banana",
                           "check": lambda ctx: True}], want="block' (the site")
    _refuses(extra_atoms=[{"id": "no_why", "check": lambda ctx: True}],
             want="needs a `why`")
    _refuses(extra_atoms=[{"id": "not_callable", "why": "x",
                           "check": "yes"}], want="callable check")
    _refuses(limits={"push": {}}, want="max_chars or max_bytes")
    _refuses(limits={"push": {"max_bytes": 0}}, want="must be positive")
    _refuses(limits={"push": {"max_chars": 10},
                     "PUSH": {"max_chars": 20}}, want="twice")
    _refuses(extra_atoms=[{"id": "over_push_limit", "why": "x",
                           "check": lambda ctx: True}],
             limits={"push": {"max_chars": 10}}, want="collide")


def test_two_deployments_in_one_process_do_not_mix_their_platform_rules(
        tmp_path):
    """The registry is keyed by pack, and only the active pack's atoms run.

    Two deployments in one process is not hypothetical: that is what the suite
    does on every round, and in M3 `soc find`/`trace` forwards to another
    platform's deployment inside the same interpreter. A global rule list would
    have PTT's byte limit judging a Facebook comment — which is M0.2 ③'s container
    bug arriving by a different door.
    """
    strict_cfg = _deploy(tmp_path, "strict_c", pack=StrictPack())
    lenient_cfg = _deploy(tmp_path / "len", "lenient_c", limits={
        "comment": {"max_chars": 10_000}})
    assert atoms.limits_report()["comment"]["max_chars"] == 10_000, \
        "the last deployment to bind is the one whose rules are in force"
    _h, blocks, _c = atoms.pack_findings(_ctx(OVER, kind="comment"))
    assert blocks == [], "under the lenient pack this text is fine"
    cfg_mod.load(config=str(strict_cfg.paths.config),
                 state=str(strict_cfg.paths.state))
    _h, blocks, _c = atoms.pack_findings(_ctx(OVER, kind="comment"))
    assert [b["atom"] for b in blocks] == ["strict.over_comment_limit"], blocks
    assert lenient_cfg.problems() == [] and strict_cfg.problems() == []


def test_the_packs_own_grammar_still_decides_containers(tmp_path, capsys):
    """A regression wall for ④'s own plumbing: the strict pack borrows Facebook's
    grammar, and if the borrowed grammar had been wired up wrongly, the blocks
    above would be blocking for the wrong reason. So the containers are checked."""
    f = _strict(tmp_path, capsys)
    scope = f.status()["scope"]
    keys = {c["key"] for c in scope}
    assert any(k.startswith("groups/") for k in keys) and \
        any(k.startswith("page/") for k in keys), keys
    assert all(c["url"] for c in scope), scope
    sent_none = f.spool() == []
    r, _ = _answer_one(f, UNDER)
    assert r.json["data"]["gate"] in ("tier", "hold"), r.json
    assert sent_none and f.spool() == [], \
        "a text inside the pack's limit behaves exactly as it did before ④: the " \
        "new tier must be inert when nothing violates it, or the feature is a " \
        "tax on every platform that does not have the rule"
