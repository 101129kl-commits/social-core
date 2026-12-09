"""Consent: the operator's brake, enforced in the core instead of in a prompt.

The rewrite already refused to act outside the scope, and already held drafts
that a gate flagged. What it did not have was a switch that a *person* owns:
until now a fresh folder with a login could send on day one, on settings nobody
had read, with nobody on record saying yes.

These six checks are the behaviour change:

1. no consent record -> the deployment rehearses (patrols, gates, drafts,
   queues, paces) and clicks nothing;
2. `facebook consent grant` -> the same deployment starts sending, and the grant is
   written down;
3. changing a guarded knob -> sends go back on hold until the difference is
   shown and accepted, and the difference is printed as
   `limits.daily_comment_cap: 40 -> 400`, not as "settings changed, ok?";
4. a knob that cannot change what gets sent never holds a send (the ledger must
   not cry wolf, or people stop reading it);
5. `facebook consent revoke` -> back on rehearsal, with a timestamp and a note;
6. `facebook onboard` -> the setup answers in one call, and going live is still a
   separate explicit decision.

Every check talks to the tool the way an agent does — through the CLI — and
peeks at the database and the append-only streams for the truth underneath.
"""

import json
import time
from pathlib import Path

from conftest import Facebook, GROUP, cfg_text, pace_advance

# Short enough to auto-send (gate.max_auto_len is 40 in the harness config).
SENTENCES = [
    "讓我幫你看看,週六我在場,可以在門口發水果。",
    "我帶水果去,三點到,需要幫忙搬桌子嗎?",
    "週六見,記得帶水果,桌子我來搬。",
    "聚會地點我幫你問,有人要帶甜點嗎?",
    "我可以在門口分水果,需要幾張桌子?",
    "芋圓聽起來很棒,我帶水果來配。",
    "需要幫手就說一聲,我提早到幫你搬桌。",
    "甜點我帶兩份,一份留給大家試吃。",
    "聚会照片我會貼上來,記得去看一眼。",
    "自來水記得裝,週六上午我們會洗地板。",
]


def _fresh(**gate):
    """A deployment whose drafts may auto-queue, so the only thing under test
    is consent. The first-seen-author rule is a second human gate, and a test
    that tripped on both could not say which one fired."""
    text = cfg_text(gate_extra=gate.get("gate_extra",
                                        "hold_first_seen_author = false"))
    return text


def _gate(pay):
    """The gate the last round left behind, for the next round's advance.

    `drain.pace_until` is already in the `facebook step --json` payload (the drain
    embeds the pacer snapshot), so reading the pacer's schedule costs these
    helpers nothing they did not already pay.
    """
    return float(((pay or {}).get("drain") or {}).get("pace_until") or 0.0)


def _answer_the_round(f, texts, pace_until=0.0):
    """One round, after the harness moved the pacer's clock by what it still owed.

    The old version stepped and hoped. Its docstring for `_until_sent` below
    already admitted that a round budget stopped being enough "once a round grew
    more observation work to do" — what it never said is that the budget was
    really a wall-clock budget wearing a disguise, so the wait was "has this
    box been busy long enough for the gap to pass". `pace_advance` hands the
    pacer's own clock exactly the time the previous round asked for (plus the
    0.25 s that turns "the gap is over" into a fact rather than a coincidence),
    so the round count is left as what it actually is: a safety net.
    """
    clock = f.clock
    assert clock is not None, \
        "no harness clock: the fake_clock fixture did not install one"
    r = f.round(advance=pace_advance(pace_until, clock.time()))
    assert r.rc == 0, r
    for order in r.json["orders"]:
        if not texts.__length_hint__():
            break
        kind, oid = order.get("order_kind"), order.get("order_id")
        if kind == "triage":
            got = f.answer(oid, verdict="ai_auto",
                           reason="a plain question in a group I joined")
            gid = (got.json.get("data") or {}).get("gen_order")
            if gid and texts.__length_hint__():
                f.answer(gid, text=next(texts))
        elif kind == "gen":
            f.answer(oid, text=next(texts))
    return r.json


def _rounds(f, texts, n=3):
    pace = 0.0
    for _ in range(n):
        pace = _gate(_answer_the_round(f, texts, pace_until=pace))
    return f


def _until_sent(f, texts, at_least=1, rounds=14):
    """Round until the wire shows `at_least` real sends, or the round budget runs
    out — then report what the wire shows.

    Consent holds a send; the pacer only delays it. Only the hold is what these
    scenarios are about, so waiting on the wire (rather than asserting after a
    fixed number of rounds) keeps the claim about consent. The round count is
    now only a safety net: the wait itself is the pacer's clock, advanced by the
    gate that round reported, so "the check waited long enough" no longer
    depends on how fast this machine happens to be. That was the third
    appearance of the same measurement defect in docs/KNOWN-FLAKINESS.md (§5),
    and it is what M0.2 ⑦ was for.
    """
    pace = 0.0
    for _ in range(rounds):
        if len(_sent(f)) >= at_least:
            return len(_sent(f))
        pace = _gate(_answer_the_round(f, texts, pace_until=pace))
    return len(_sent(f))


def _insert_events(f, n=2, start=900):
    """Fresh comments, the way a patrol would have left them.

    A test that needs "work arrived after the settings changed" cannot rely on
    the fake feed replaying itself — patrol dedup exists precisely so a repeat
    read does not become a second event — so the test puts rows in the one
    database, which is also what an operator with a live deployment can check.
    """
    now = time.time() - 60
    for i in range(n):
        eid = f"x{start + i}"
        author = f"作者{start + i}"
        text = f"這句是第 {start + i} 個新留言,讓我想回應一下"
        f.db().execute(
            "INSERT INTO events (kind,author,author_norm,text,url,"
            "external_id,container_id,ts,status,dedup) "
            "VALUES (?,?,?,?,?,?,1,?,'open',?)",
            ("comment", author, author, text,
             f"https://www.facebook.com/groups/1234567890/posts/{eid}/",
             eid, now, f"comment|{eid}|{author}|{text[:120]}"))
    f.db().commit()


def _sent(f):
    """Actions the provider really clicked: a dry-run send is recorded as done
    with `no-send` in its result, which is what the `--no-send` scenario has
    always asserted, so the marker is the contract."""
    return [a for a in f.actions() if a["status"] == "done"
            and "no-send" not in (a["result"] or "")]


def _rehearsed(f):
    return [a for a in f.actions() if a["status"] == "done"
            and "no-send" in (a["result"] or "")]


def _ledger(f):
    path = Path(f.state) / "consent.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---------------------------------------------------------------- 1. rehearsal
def test_a_fresh_deployment_patrols_drafts_and_queues_but_clicks_nothing(
        tmp_path, capsys):
    f = Facebook(tmp_path, capsys, _fresh())
    f.setup(consent=False)                # persona + scope, and NO agreement
    texts = iter(SENTENCES)
    _rounds(f, texts)

    assert _rehearsed(f) and not _sent(f), (f.actions(),)
    assert f.drafts(), "the pipeline should have produced drafts"
    assert f.audit('"event": "done"') >= 1, "the pacer still drained the queue"
    # and the work is still visible the way it always was: an agent can trace
    # a rehearsal exactly like a real send, which is the point of week one
    trace_id = f.drafts()[0]["event_id"]
    t = f("trace", f"e{trace_id}", json=True)
    assert t.rc == 0, t

    s = f.status()
    assert s["dry_run"] is True, s
    assert any("consent" in str(x).lower() for x in s["dry_run_reasons"]), s
    assert s["consent"]["dry_run"] is True and s["consent"]["required"] is True, s

    # the round says it too: an agent that never reads `status` still cannot
    # mistake a rehearsal for work that went out
    r = f.json("step")
    assert r["dry_run"] is True, r
    assert any("consent" in str(x).lower() for x in r["dry_run_reasons"]), r
    h = f("step")
    assert "DRY RUN" in h.out.upper(), h

    # the risk officer lists it as something for a human to look at
    risk = f.json("risk")
    assert any("consent" in json.dumps(v, ensure_ascii=False).lower()
               for v in risk.values()), risk

    # doctor treats a deployment that cannot send as not ready, and names the
    # command that clears it instead of leaving the agent to invent a question
    d = f("doctor", json=True)
    assert d.rc == 1, d
    assert any("consent" in p.lower() for p in d.json["problems"]), d
    assert any("consent" in item["command"] for item in d.json["setup"]), d.json["setup"]
    # the ask names what it would start: nothing has gone out, and that is the
    # whole reason granting here is cheap — a rehearsal, not a live account.
    # The track record is its own problem line, so the agent reads both together.
    cons = " | ".join(p for p in d.json["problems"] if "consent" in p.lower())
    assert "nothing has gone out yet" in cons, cons

    c = f.json("consent", "show")
    assert c["granted"] is False and c["dry_run"] is True, c
    assert c["command"], c                       # what to do about it, spelled out
    # and it says what has happened so far, in numbers and in the JSON too
    assert c["track_record"]["sends_done"] == 0, c["track_record"]
    assert c["track_record"]["rehearsed"] >= 1, c["track_record"]
    human = f("consent", "show")
    assert "consent" in human.out.lower(), human
    assert "facebook consent grant" in human.out, human
    assert "nothing has gone out yet" in human.out, human


# ------------------------------------------------------------------ 2. the yes
def test_granting_the_agreement_lets_the_work_go_out_and_writes_it_down(
        tmp_path, capsys):
    """The two gates are independent, and this is the operator's real flow:
    the gate held a first-time author for approval, and consent held the whole
    deployment. Agreeing does not approve anybody's comment; approving does not
    agree to the settings."""
    f = Facebook(tmp_path, capsys, cfg_text())        # first-seen authors are held
    f.setup(consent=False)
    texts = iter(SENTENCES)
    _rounds(f, texts, 2)
    assert not _sent(f), f.actions()
    held = f.pending()
    assert held, "a first contact with a stranger should wait for an approval"
    draft_id = held[0]["draft_id"]

    g = f("consent", "grant", "--note", "caps read; group 1234567890 only",
          json=True)
    assert g.rc == 0 and g.json["hash"], g
    assert f.status()["dry_run"] is False, f.status()

    # the approval is a separate decision, and it still has to be made
    assert f("ok", str(draft_id)).rc == 0, f("ok", str(draft_id))
    _rounds(f, texts, 3)
    assert _until_sent(f, texts), \
        "after both decisions the reply should really go out (pacer permitting)"
    newest = f.actions()[-1]
    assert newest["status"] == "done" and "no-send" not in (newest["result"] or ""), newest

    # the agreement is on record: one append-only line, with a note, a hash and
    # the time, and `facebook consent history` reads it back
    rows = _ledger(f)
    assert [r["event"] for r in rows] == ["consent_granted"], rows
    assert rows[0]["hash"] == g.json["hash"], rows
    assert "group 1234567890" in rows[0]["note"], rows
    hist = f.json("consent", "history")
    assert hist["count"] == 1 and hist["history"][0]["event"] == "consent_granted", hist
    assert hist["ledger"].endswith("consent.jsonl"), hist
    # the same trail is queryable with the log verb everything else uses
    v = f.json("log", "--stream", "consent")
    assert v["vocabulary"].get("consent/consent_granted") == 1, v

    shown = f("consent", "show")
    assert g.json["hash"] in shown.out, shown
    assert "caps read" in shown.out, shown
    # The screen that asks for agreement also says what has already happened
    # under the settings, so "may it click?" is not asked blind. Here, real
    # sends have gone out, and the track record has to show them.
    tr = f.json("consent", "show")["track_record"]
    assert tr["sends_done"] >= 1 and tr["last_send_day"], tr
    # the two numbers must not blur. This scenario rehearsed before the grant, so
    # the deployment now has both kinds of finished action: a rehearsal ends as a
    # `done` row too, and counting those as "sends gone out" would tell an
    # operator the account has been live when nothing touched the wire.
    assert tr["rehearsed"] >= 1, tr
    assert tr["sends_done"] >= 1 and tr["rehearsed"] >= 1, tr
    # The number on the consent screen is the number on the wire. Finished
    # actions include rehearsals, so only the `no-send` marker separates the two,
    # and this is where that separation is actually checked.
    assert tr["sends_done"] == len(_sent(f)), (tr, len(_sent(f)))
    assert "rehearsed" in shown.out and "gone out" in shown.out, shown


# ---------------------------------------------------- 3. a guarded change asks
def test_raising_a_cap_asks_before_anything_else_goes_out(tmp_path, capsys):
    f = Facebook(tmp_path, capsys, _fresh())
    f.setup()
    texts = iter(SENTENCES)
    _rounds(f, texts, 3)
    assert _sent(f), "the first batch should already have gone out"
    before = len(_sent(f))
    g = f("config", "set", "limits.daily_comment_cap", "400", json=True)
    assert g.rc == 0 and g.json["guarded"] is True, g
    assert g.json["next"] == "facebook consent grant", g

    c = f.json("consent", "show")
    assert c["pending"] is True and c["dry_run"] is True, c
    row = next((x for x in c["changed"]
                if x["key"] == "limits.daily_comment_cap"), None)
    assert row, c
    assert str(row["before"]) == "40" and str(row["after"]) == "400", row
    assert row["guarded"] is True, row
    assert row["why"], row                       # what it would change, in words

    # the human view shows the number, not a ceremony: an operator reading a
    # screen should see `40 -> 400` and decide, not click through a dialog
    human = f("consent", "show")
    assert "daily_comment_cap" in human.out and "400" in human.out, human
    assert "->" in human.out, human
    assert "GUARDED" in human.out.upper(), human

    _insert_events(f, 2, start=910)
    _rounds(f, texts, 3)
    assert len(_sent(f)) == before, "a guarded change must hold the next send"
    assert _rehearsed(f), "the rehearsal went on while it waited"
    assert f.status()["dry_run"] is True, f.status()

    g2 = f("consent", "grant", "--note", "400 is what I meant", json=True)
    assert g2.rc == 0, g2
    assert f.json("consent", "show")["dry_run"] is False
    _insert_events(f, 2, start=930)
    after = _until_sent(f, texts, at_least=before + 1)
    assert after > before, \
        f"accepting the difference must resume sends (before={before}, " \
        f"after={after}, dry_run={f.json('consent', 'show')['dry_run']})"

    # A scope change is the guarded one that is hardest to read, because the
    # snapshot row is a list of container dicts: "2 item(s) -> 3 item(s)" is
    # true and useless at the moment of deciding, since the scope is exactly the
    # change that says which group or page the tool may now touch. So the diff
    # names the container that arrived, and points at the verb that shows the
    # rest of it (risk flag, enabled, url) — which also pins that verb's name.
    added_url = "https://www.facebook.com/pages/SomeoneElse/555666"
    a2 = f("scope", "add", added_url, json=True)
    assert a2.rc == 0, a2
    shown = f.json("consent", "show")
    scope = [c for c in shown["changed"] if c["key"] == "state.scope"]
    assert scope, shown["changed"]
    assert scope[0]["added"] == ["pages/555666"], scope[0]
    assert scope[0]["look"].startswith("facebook scope list"), scope[0]
    human2 = f("consent", "show")
    assert "added pages/555666" in human2.out, human2
    assert "facebook scope list" in human2.out, human2
    assert f.status()["dry_run"] is True, \
        "a new container is a guarded change: the sends go back on hold"
    assert f("consent", "grant", "--note", "added the second page").rc == 0

    hist = f.json("consent", "history")
    assert hist["count"] >= 2, hist
    granted = [r for r in hist["history"] if r["event"] == "consent_granted"]
    assert any(r.get("changed") for r in granted), hist
    assert any("daily_comment_cap" in json.dumps(r, ensure_ascii=False)
               for r in granted), "the ledger must record what was agreed to"


# ------------------------------------------- 4. the knob that must not nag you
def test_a_knob_that_cannot_change_what_gets_sent_never_holds_a_send(
        tmp_path, capsys):
    f = Facebook(tmp_path, capsys, _fresh())
    f.setup()
    texts = iter(SENTENCES)
    before = _until_sent(f, texts)
    assert before, "sends should already be flowing"

    g = f("config", "set", "digest.hour", "5", json=True)
    assert g.rc == 0 and g.json["guarded"] is False, g
    assert g.json["next"] == "", "a non-guarded knob must not demand agreement"

    c = f.json("consent", "show")
    assert c["policy"]["recheck_guarded"] is True, c   # the policy IS strict...
    assert c["dry_run"] is False, c                    # ...and this still passes
    x = f.json("config", "explain", "digest.hour")
    assert x["guarded"] is False and x["readers"].startswith("soc/"), x

    _insert_events(f, 2, start=940)
    after = _until_sent(f, texts, at_least=before + 1)
    assert after > before, \
        f"a report hour held a reply: consent dry_run=" \
        f"{f.json('consent', 'show')['dry_run']} " \
        f"(before={before}, after={after})"
    assert f.json("consent", "show")["dry_run"] is False, \
        "and consent never once asked to be re-confirmed"


# ----------------------------------------------------------------- 5. take it back
def test_revoking_the_agreement_puts_it_back_on_rehearsal(tmp_path, capsys):
    f = Facebook(tmp_path, capsys, _fresh())
    f.setup()
    texts = iter(SENTENCES)
    _rounds(f, texts, 3)
    sent_at_revoke = len(_sent(f))
    assert sent_at_revoke, "sends should already be flowing"

    rv = f("consent", "revoke", "--note", "something looked off in the last reply",
           json=True)
    assert rv.rc == 0 and rv.json["revoked"] is True and rv.json["was"], rv
    s = f.status()
    assert s["dry_run"] is True, s
    assert any("consent" in str(x).lower() for x in s["dry_run_reasons"]), s

    # withdrawing twice is not a thing that happened
    assert f("consent", "revoke", json=True).rc == 1

    _insert_events(f, 2, start=950)
    _rounds(f, texts, 3)
    assert len(_sent(f)) == sent_at_revoke, "a withdrawn agreement must stop sending"

    rows = _ledger(f)
    names = [r["event"] for r in rows]
    assert names == ["consent_granted", "consent_revoked"], names
    assert "something looked off" in rows[1]["note"], rows
    assert rows[1]["hash"] == rv.json["was"], rows
    # `ts` on the grant line is when the agreement was made, so a revoke that
    # quotes the grant it is undoing must point at the same instant
    assert rows[1]["was_granted_at"] == rows[0]["ts"], rows
    v = f.json("log", "--stream", "consent")
    assert {"consent_granted", "consent_revoked"} <= {r["event"] for r in
                                                      v["records"]}, v

    # and giving it back is one command, which is what makes revoke usable as a
    # "stop, look at the last hour" button instead of a reinstallation
    g = f("consent", "grant", "--note", "looked, it was fine", json=True)
    assert g.rc == 0 and f.status()["dry_run"] is False
    _insert_events(f, 2, start=960)
    _rounds(f, texts, 3)
    assert _until_sent(f, texts, at_least=sent_at_revoke + 1) > sent_at_revoke, \
        "a renewed agreement must let the work out again"
    assert [r["event"] for r in _ledger(f)] == ["consent_granted",
                                                "consent_revoked",
                                                "consent_granted"]


# ------------------------------------------------------------------ 6. onboard
def test_one_onboard_call_sets_the_answers_and_going_live_is_still_a_choice(
        tmp_path, capsys):
    # the harness gate shape, not the shipped one: the two-human-gate flow
    # (first contact waits for an approval, and consent waits for the operator)
    # is pinned by the grant scenario above, and this one is about onboard
    f = Facebook(tmp_path, capsys, _fresh())
    assert f("init").rc == 0

    r = f("onboard", "--url", GROUP, "--persona", "gentle_auntie",
          "--goal", "keep the reply threads warmer than the post",
          "--set", "limits.daily_comment_cap=20",
          "--retention", "events_days=7,audit_days=14",
          "--consent", "I read the caps and the container list",
          "--dry-run", json=True)
    assert r.rc == 0, r
    assert r.json["doctor_ok"] is True, r
    assert r.json["problems"] == [], r
    assert r.json["asks"] == [], r            # nothing else is waiting on you
    applied = " ".join(r.json["applied"])
    assert "gentle_auntie" in applied and "20" in applied, r

    s = f.status()
    assert any(c["key"] == "groups/1234567890" for c in s["scope"]), s
    assert s["persona"]["id"] == "gentle_auntie", s
    local = (f.home / "local.toml").read_text(encoding="utf-8")
    assert "daily_comment_cap" in local and "events_days" in local, local

    c = f.json("consent", "show")
    assert c["granted"] is True and c["policy"]["recheck_guarded"] is True, c
    assert "container list" in json.dumps(c, ensure_ascii=False), c

    # the rehearsal switch is a separate decision, and onboard kept it on
    assert f.status()["dry_run"] is True, f.status()
    _insert_events(f, 2, start=970)
    texts = iter(SENTENCES)
    _rounds(f, texts, 3)
    assert not _sent(f), "onboard --dry-run must not have clicked anything"

    # running the same answers again changes nothing, and says so
    again = f("onboard", "--url", GROUP, "--persona", "gentle_auntie",
              "--goal", "keep the reply threads warmer than the post",
              "--consent", "still the same settings", json=True)
    assert again.rc == 0, again
    assert again.json["skipped"], again
    assert any("groups/1234567890" in str(x) for x in again.json["skipped"]), again

    # going live is explicit: one flag, and it re-states what it is turning on
    live = f("onboard", "--live", "--consent", "now let it send", json=True)
    assert live.rc == 0, live
    assert f.status()["dry_run"] is False, f.status()
    _insert_events(f, 2, start=980)
    _rounds(f, iter(SENTENCES), 3)
    assert _until_sent(f, texts), \
        "after the operator said live, the replies should go out (pacer " \
        "permitting): nothing should be held"

    # the daily cap that onboard set is the one the pacer honours
    shown = f.json("config", "explain", "limits.daily_comment_cap")
    assert shown["value"] == 20 and "local" in shown["layer"], shown
