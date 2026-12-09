"""Verbs the acceptance suite had never typed.

`facebook no` is the second most used verb in the hot loop (step -> answer -> ok /
**no** -> ack) and nothing tested it. The setup verbs — `persona`, `goal`,
`notable`, `scope` — are how a deployment acquires a persona and a safety net
at all, and a verb that has never been run is a verb that can stay broken
until a real round needs it.

Everything here runs offline through the CLI with the `fake` provider. Where a
behaviour would otherwise be taken on faith from the CLI's own echo, the test
reads the database or the append-only streams instead: the tool's status
columns are a claim, `state/audit.jsonl` is evidence.
"""

import json
import re
import time

from conftest import GROUP, Facebook, cfg_text


def _held_draft(f):
    """A draft the gate keeps for a human: sensitive topic, unknown author."""
    assert f.round().rc == 0
    triage = next(t for t in f.tasks() if t["order_kind"] == "triage"
                  and t["author"] == "黃阿姨")
    gen = f.answer(triage["order_id"], verdict="ai_auto",
                   reason="公投話題").json["data"]["gen_order"]
    held = f.answer(gen, text="我記得這次公投的投票時間")
    assert held.json["data"]["gate"] == "hold", held.json
    return held.json["data"]["draft_id"], gen


def test_rejecting_a_draft_sends_the_rewrite_back_to_the_agent(live):
    """A rejection is not the end of an event, it is one more lap.

    `facebook no` has to do four things at once, and the third is the one designs
    like this usually forget: the draft goes to `rejected`, the event stops
    being `open`, a gen order reopens for the SAME event, and the prompt the
    agent is then handed says it is attempt two with a rewrite hint. Without
    the third, a human's "no" silently deletes the work: the event sits
    rejected, nothing shows up in `facebook tasks`, and the person who asked the
    question never gets an answer.
    """
    f = live
    draft_id, first_gen = _held_draft(f)

    r = f("no", draft_id, "--reason", "讀起來像推銷", json=True)
    assert r.rc == 0, r
    assert "rejected" in r.json["msg"] and "reopen" in r.json["msg"]

    d = [x for x in f.drafts() if x["id"] == draft_id][0]
    assert d["status"] == "rejected", d
    assert "推銷" in (d["note"] or ""), "the reason belongs with the draft"
    ev = f.db().execute("SELECT * FROM events WHERE id=?",
                        (d["event_id"],)).fetchone()
    assert ev["status"] == "rejected"
    assert not f.pending(), "a rejected draft stops asking for approval"

    # the job is back where the agent reads it — and it is the SAME order
    # row, not a second one: "reopen, do not stack" has to be literal here,
    # or one stubborn thread accumulates a pile of open gen orders
    gens = [t for t in f.tasks() if t["order_kind"] == "gen"]
    assert len(gens) == 1, f"reject must reopen, not stack: {gens}"
    assert gens[0]["order_id"] == first_gen, (
        "the reopened job should be the same order (attempt 2), not a new "
        "one beside it")
    row = f.db().execute("SELECT * FROM work_orders WHERE id=?",
                         (gens[0]["order_id"],)).fetchone()
    assert row["status"] == "open" and int(row["attempt"]) == 2, dict(row)
    assert json.loads(row["payload_json"])["rejected_from"] == draft_id
    assert (row["style_hint"] or "").strip(), (
        "the agent must be told what to do differently — an attempt counter "
        "with no instruction is how the same bad draft comes back twice")
    assert "第 2 次" in gens[0]["prompt"], gens[0]["prompt"][-160:]
    assert gens[0]["event"]["id"] == ev["id"]

    # the operator hears about it through the same data rows as everything else
    kinds = [n["kind"] for n in f.notifications()]
    assert "rejected" in kinds, kinds

    # rejecting twice must not double-book the rewrite
    again = f("no", draft_id, json=True)
    assert again.rc == 0 and again.json["data"].get("idempotent"), again
    assert len([t for t in f.tasks() if t["order_kind"] == "gen"]) == 1
    assert int(f.db().execute("SELECT attempt FROM work_orders WHERE id=?",
                              (first_gen,)).fetchone()[0]) == 2
    # a typo'd id is a mistake, not a pipeline event
    miss = f("no", 99999, json=True)
    assert miss.rc == 1 and "no such draft" in miss.json["msg"]

    # the loop closes: the rewrite is held for the human again, under a new id
    second = f.answer(gens[0]["order_id"], text="投票時間是週六早上八點到十二點")
    assert second.json["data"]["gate"] == "hold", second.json
    new_id = second.json["data"]["draft_id"]
    assert new_id != draft_id
    assert [p["draft_id"] for p in f.pending()] == [new_id], (
        "the human sees the new attempt, and the rejected one is out of the "
        "way instead of piling up in the same list")
    assert [x for x in f.drafts()
            if x["id"] == draft_id][0]["status"] == "rejected", (
        "rejection is final unless a human reopens it")


def test_an_approval_can_edit_but_a_still_bad_edit_is_refused(live):
    """`ok --edit` reruns the text pipeline, so a human fix must clear the
    same bot-tell checks; and `--force` is the way out, which nobody will use
    unless the refusal names it."""
    f = live
    f.round()
    triage = next(t for t in f.tasks() if t["order_kind"] == "triage"
                  and t["author"] == "陳小美")
    gen = f.answer(triage["order_id"], verdict="ai_auto",
                   reason="問題").json["data"]["gen_order"]
    blocked = f.answer(gen, text="這是一段非常長的答案" * 12)
    assert blocked.rc == 2, blocked
    blocked_id = [d for d in f.drafts()
                  if d["status"] == "needs_human"][0]["id"]

    edit = "還是很長的句子所以會被擋下來喔" * 8
    still_bad = f("ok", blocked_id, "--edit", edit, json=True)
    assert still_bad.rc == 2, still_bad
    assert "--force" in still_bad.json["msg"], (
        "a refusal that does not name its own escape hatch reads like a bug")
    assert not f.actions(), "a refused approval must not have queued anything"
    assert [d for d in f.drafts() if d["id"] == blocked_id][0]["status"] \
        == "needs_human"

    forced = f("ok", blocked_id, "--edit", edit, "--force", json=True)
    assert forced.rc == 0, forced
    queued = f.actions()
    assert len(queued) == 1, queued
    wire = json.loads(queued[0]["payload"] or "{}")
    assert "還是很長的句子" in wire["text"], wire
    assert "這是一段非常長的答案" not in wire["text"], (
        "the edit has to be what leaves the box: an edit that is stored but "
        "not sent is a nicer-looking lie")
    for _ in range(8):
        f.round("--no-scout")
        if f.spool():
            break
    spooled = f.spool()
    assert spooled and "還是很長的句子" in spooled[0]["text"], spooled

    again = f("ok", blocked_id, json=True)
    assert again.rc == 0, again
    assert again.json["data"].get("idempotent"), (
        "approving a draft that is already queued/sent must not put a second "
        "copy on the wire")


def test_the_setup_verbs_are_what_the_generation_prompt_is_made_of(tmp_path,
                                                                   capsys):
    """`persona` and `goal` are not diary entries: they are the text of the
    job handed to the model — read live, so changing one does not require
    reopening every open order."""
    f = Facebook(tmp_path, capsys, cfg_text())
    assert f("init", "--no-seed", json=True).rc == 0

    p = f("persona", "new", "nightowl", "--name", "阿婕", "--archetype",
          "夜班護理師", "--personality", "慢半拍，短句，不用驚嘆號",
          "--goal", "把班上完，幫人回答問題", "--taboo", "政治",
          "--sample", "剛下夜班，回得慢一點", "--sample", "這個我不太懂",
          "--sample", "早安，記得喝水", "--voice", "tone=slow",
          "--use", json=True)
    assert p.rc == 0, p
    wrote = p.json["path"]
    assert "personas" in wrote and "nightowl.toml" in wrote, p.json
    assert wrote.startswith(str(f.state)), (
        "a custom persona belongs to the deployment folder it was written "
        "from — that folder is what gets copied to another machine")
    text = open(wrote, encoding="utf-8").read()
    assert "阿婕" in text and "政治" in text
    assert not re.search(r"[A-Za-z]:[\\/]", text), (
        "the persona file must not carry an absolute path: the repo rule is "
        "that the folder you copy keeps working wherever it lands")

    assert f("persona", "show", json=True).rc == 0, (
        "an active, complete persona must not report problems")
    st = f.status()
    assert st["persona"]["id"] == "nightowl"
    assert "把班上完" in st["persona"]["goal"]

    # an incomplete persona is refused when it is written, not at send time,
    # and the message names the field that is missing
    half = f("persona", "new", "halfbaked", "--name", "半殘")
    assert half.rc == 1, half
    assert "personality" in half.out + half.err, half

    # what the agent is actually handed, not just the row that was written
    assert f.round().rc == 0
    tri = f.task("triage")
    gen = f.answer(tri["order_id"], verdict="ai_auto",
                   reason="求助").json["data"]["gen_order"]
    before = next(t for t in f.tasks() if t["order_id"] == gen)["prompt"]
    assert "阿婕" in before and "把班上完" in before, before[:200]
    assert "剛下夜班" in before, (
        "the persona's own sample lines are part of the brief")

    # `goal set` overrides the persona file, and order_payload regenerates the
    # prompt live — the doc promises it, so the test checks it on an order
    # that was opened BEFORE the goal changed
    g = f("goal", "set", "幫社團的人把時間講清楚", json=True)
    assert g.rc == 0 and "幫社團的人把時間講清楚" in g.json["goal"]
    after = next(t for t in f.tasks() if t["order_id"] == gen)["prompt"]
    assert "幫社團的人把時間講清楚" in after, after[-200:]
    assert "把班上完" not in after, (
        "a prompt that only refreshes on a NEW order would leave the agent "
        "writing to the old goal for the rest of the day")
    assert f("goal", "show", json=True).json["goal"] \
        == "幫社團的人把時間講清楚"

    # `persona style` learns from the tool's own sent lines plus the persona's
    # sample lines, and the learned profile must reach that same live prompt
    style = f("persona", "style", "--limit", "5", json=True)
    assert style.rc == 0, style
    assert style.json["samples"] >= 3, style.json
    ident = f.status()["identity"]
    prof = f.state / f"style_{ident}.json"
    assert prof.exists(), f"style profile was not written to {prof}"
    grown = next(t for t in f.tasks() if t["order_id"] == gen)["prompt"]
    assert len(grown) > len(after), (
        "`facebook persona style` prints 'it goes into every generation prompt "
        "from now on' — a profile that is written and never read back is the "
        "same class of defect as a guard page nobody calls")

    # switching persona clears the hand-set goal, so the new character's own
    # purpose governs instead of the old one's ambition
    sw = f("persona", "use", "gentle_auntie", json=True)
    assert sw.rc == 0 and sw.json["persona"] == "gentle_auntie", sw
    assert f.status()["persona"]["id"] == "gentle_auntie"
    assert "幫社團的人把時間講清楚" not in f.status()["persona"]["goal"], (
        "a leftover goal from the previous persona is a persona the model "
        "has never been told about")


def test_notables_verb_is_the_only_hands_on_the_safety_net(live):
    """The table that decides "this person must never get an AI reply" is
    editable only through `facebook notable`, and it refuses an unevidenced
    verdict — a guess about a famous person is exactly the mistake this table
    exists to survive."""
    # the `live` fixture scopes the seed star's page too, which is how
    # 韓國瑜's events get patrolled at all: a deployment with no containers
    # has no events, and a safety net with no events proves nothing
    f = live
    before = f.status()["notable_summary"].get("notable", 0)

    no_proof = f("notable", "upsert", "陳姓里長", "--status", "notable",
                 "--category", "政治人物")
    assert no_proof.rc == 1, no_proof
    # `die()` is "rc + one line", and the line goes to stderr; an agent that
    # only reads stdout still has the rc and the reason
    assert "evidence" in no_proof.out + no_proof.err, no_proof

    made = f("notable", "upsert", "陳姓里長", "--status", "notable",
             "--category", "政治人物", "--confidence", "0.9",
             "--evidence", "里長辦公處公開資料，加上報載", json=True)
    assert made.rc == 0, made
    nid = made.json["id"]

    check = f("notable", "check", "陳姓里長", json=True)
    assert check.json["status"] in ("notable", "public_person"), check.json
    human = f("notable", "check", "陳姓里長")
    assert "人工" in human.out or "manual" in human.out, human.out
    after = f.status()["notable_summary"].get("notable", 0)
    assert after == before + 1, (before, after,
                                 "`facebook status` must count the safety net, "
                                 "and the unevidenced upsert must not have "
                                 "added a row of its own")

    # the consequence, not just the row: an auto verdict is outvoted by a
    # confirmed notable (韓國瑜 comes from the shipped seed)
    assert f.round().rc == 0
    tri = next(t for t in f.tasks() if t["order_kind"] == "triage"
               and t["author"] == "韓國瑜")
    k = f.answer(tri["order_id"], verdict="ai_auto", reason="親民")
    assert k.rc == 0 and k.json["data"].get("policy_hit"), k.json
    assert "manual" in k.json["msg"], k.json

    # FB hands one person several display names; merge collapses them
    f("notable", "upsert", "陳里長", "--status", "watch", "--evidence",
      "同一個人的另一個顯示名", json=True)
    rows = f.json("notable", "list", "--limit", "50")["notables"]
    names = [r["name"] for r in rows]
    assert "陳姓里長" in names and "陳里長" in names, names
    other = next(r for r in rows if r["name"] == "陳里長")

    merged = f("notable", "merge", other["id"], nid, "--evidence",
               "同一人，同一個辦公處", json=True)
    assert merged.rc == 0, merged
    left = [r["name"] for r in f.json("notable", "list",
                                      "--limit", "50")["notables"]]
    assert "陳里長" not in left, left
    assert f("notable", "merge", 99998, 99999).rc == 1

    gone = f("notable", "delete", "陳姓里長", json=True)
    assert gone.rc == 0 and gone.json["deleted"] == "陳姓里長"
    assert f("notable", "check", "陳姓里長",
             json=True).json["status"] not in ("notable", "public_person"), (
        "deleting the record must release the safety net, not leave a ghost "
        "verdict that keeps forcing manual")
    assert f("notable", "delete", "不存在的人").rc == 1
    seeded = f("notable", "seed", json=True)
    assert seeded.rc == 0 and seeded.json["seeded"] >= 1


def test_scope_verbs_move_the_guard_that_refuses_to_act(tmp_path, capsys):
    """`scope add/on/off/risk` edit the one table that says where facebook may
    touch anything — and `risk high` has to reach the gate, or the flag is
    decoration."""
    f = Facebook(tmp_path, capsys, cfg_text())
    assert f("init", "--no-seed", json=True).rc == 0
    assert f("persona", "use", "gentle_auntie", json=True).rc == 0

    add = f("scope", "add", GROUP, "--risk", "high", "--note", "測試社團",
            json=True)
    assert add.rc == 0, add
    rows = f.json("scope", "list")["scope"]
    assert len(rows) == 1 and rows[0]["risk"] == "high", rows
    assert rows[0]["enabled"]
    assert "測試" in add.json["container"]["note"]
    assert "測試" in rows[0]["note"], (
        "`scope list` shows risk and last_error but must also show why the "
        "operator flagged the container, or the flags look arbitrary a week "
        "later — and the note has to survive `--json`")
    cid = rows[0]["id"]

    # the guard's teeth: a container flagged high-risk holds its drafts
    assert f.round().rc == 0
    tri = f.task("triage")
    gen = f.answer(tri["order_id"], verdict="ai_auto",
                   reason="提問").json["data"]["gen_order"]
    held = f.answer(gen, text="週六上午有導覽，來不來都行")
    assert held.json["data"]["gate"] == "hold", held.json
    joined = " ".join(held.json["data"]["reasons"])
    assert "risk" in joined.lower() or "高風險" in joined, joined

    assert f("scope", "off", cid, json=True).rc == 0
    assert not f.json("scope", "list")["scope"][0]["enabled"]
    f("scope", "on", cid, json=True)
    assert f.json("scope", "list")["scope"][0]["enabled"]
    f("scope", "risk", cid, "normal", json=True)
    assert f.json("scope", "list")["scope"][0]["risk"] == "normal"
    assert f("scope", "risk", cid, "sideways").rc == 1, (
        "an unknown risk level is still refused loudly — it is not a typo that "
        "silently stores 'sideways' — but since ⑤ it exits 1, which is what "
        "facebook's own exit table has always promised for a bad argument. It used to "
        "leak argparse's own 2, and 2 in facebook's language means 'a human has to "
        "decide': a caller following the documented meaning of the number it just "
        "got would have phoned somebody over a typo. The core answer is rc 4, "
        "`usage_value`; the dialect table decides that facebook hears 1 and PTT hears "
        "4 (tests/test_core_result.py asserts the whole table).")
    assert f("scope", "off", 4242).rc == 1, (
        "switching a container that is not in scope must say so")


def test_a_refused_write_lands_in_the_right_place(tmp_path, capsys):
    """The scripted failure modes in [providers.fake] (needs_human / blocked /
    permanent, plus reads that fail) exist so the pipeline's error paths run
    offline. Nothing used them, which made "what happens when Facebook says
    no" the least tested code in the repo — and it is the code that runs on
    the worst day."""
    f = Facebook(tmp_path, capsys, cfg_text(
        gate_extra="hold_first_seen_author = false",
        providers_extra='    fail = {comment = "needs_human"}\n'))
    f.setup()
    assert f.round().rc == 0
    tri = next(t for t in f.tasks() if t["order_kind"] == "triage"
               and t["author"] == "陳小美")
    gen = f.answer(tri["order_id"], verdict="ai_auto",
                   reason="問題").json["data"]["gen_order"]
    sent = f.answer(gen, text="週六早上八點開始，場地開放")
    assert sent.rc == 0, sent
    assert f.actions(), "the draft should have been queued (gate opened)"

    for _ in range(6):
        f.round("--no-scout")
        if any(d["status"] == "needs_human" for d in f.drafts()):
            break
    held = [d for d in f.drafts() if d["status"] == "needs_human"]
    assert held, "a write that needs a human must surface there, not vanish"
    assert "scripted needs_human" in (held[0]["note"] or ""), held[0]
    assert [a["status"] for a in f.actions()] == ["needs_human"], (
        "the queue row keeps its own record of why; the draft mirrors it")
    assert f.audit('"event": "needs_human"') >= 1, (
        "the audit stream must show the refusal, or `facebook trace` cannot "
        "reconstruct why nothing went out")
    assert not f.spool(), "needs_human means nothing reached the wire"


def test_a_temporary_block_parks_the_identity_and_keeps_the_work(tmp_path,
                                                                 capsys):
    """`fail = {comment = "blocked"}` is the closest thing to Facebook saying
    "slow down" that can run offline, and the response has to be
    identity-level.

    Three things must be true at once, and each one used to be a way to lose
    an afternoon: the cooldown must include reads (keep poking while throttled
    lengthens the recovery), the draft must not spend retry attempts on an
    environment condition (attempts burned while FB was quiet about it delete
    a reply that would have gone out by itself later), and the reason must be
    legible — an operator who cannot tell a speed bump from a security
    checkpoint will "fix" it by lowering caps that were never the problem.
    """
    f = Facebook(tmp_path, capsys, cfg_text(
        gate_extra="hold_first_seen_author = false",
        providers_extra='    fail = {comment = "blocked"}\n'))
    f.setup()
    assert f.round().rc == 0
    tri = next(t for t in f.tasks() if t["order_kind"] == "triage"
               and t["author"] == "陳小美")
    gen = f.answer(tri["order_id"], verdict="ai_auto",
                   reason="問題").json["data"]["gen_order"]
    assert f.answer(gen, text="週六早上八點開始，場地開放").rc == 0

    for _ in range(6):
        f.round("--no-scout")
        if f.status()["pacer"]["cooldown_until"]:
            break
    snap = f.status()["pacer"]
    assert snap["cooldown_until"] > time.time() - 5, snap
    assert "scripted block" in (snap["cooldown_reason"] or ""), (
        "the cooldown must carry why it exists")
    row = f.actions()[0]
    assert row["status"] in ("queued", "retrying", "scheduled"), row
    assert int(row["attempts"]) <= 1, (
        "a temporary block must not consume the draft's retry budget")
    findings = f("risk", json=True).json["findings"]
    assert any("scripted block" in x for x in findings), findings
    assert not f.spool(), "a blocked send is not a send"


def test_a_permanent_refusal_drops_the_send_not_the_person(tmp_path, capsys):
    """Graph 506-style "this cannot be done" must stop retrying (each blind
    retry is another request on a rejected call) without pretending the
    conversation was resolved."""
    f = Facebook(tmp_path, capsys, cfg_text(
        gate_extra="hold_first_seen_author = false",
        providers_extra='    fail = {comment = "permanent"}\n'))
    f.setup()
    assert f.round().rc == 0
    tri = next(t for t in f.tasks() if t["order_kind"] == "triage"
               and t["author"] == "陳小美")
    gen = f.answer(tri["order_id"], verdict="ai_auto",
                   reason="問題").json["data"]["gen_order"]
    assert f.answer(gen, text="週六早上八點開始，場地開放").rc == 0
    for _ in range(4):
        f.round("--no-scout")
    assert [a["status"] for a in f.actions()] == ["dropped"], f.actions()
    assert [d["status"] for d in f.drafts()] == ["failed"], (
        "the draft mirrors what the queue decided, so `facebook pending` and "
        "`facebook trace` agree with the wire")
    assert f.audit('"event": "dropped"') >= 1, "the stream must show the drop"
    assert not f.spool()
    ev = f.db().execute("SELECT status FROM events ORDER BY id LIMIT 1"
                        ).fetchone()
    assert ev["status"] in ("drafted", "open"), (
        "one dead send must not mark the person's question settled; the next "
        "round or a human can still answer it")


def test_a_send_that_cannot_be_verified_stops_instead_of_retrying(tmp_path,
                                                                   capsys):
    """`unverified = {comment = 1}` stands for the worst ambiguity in this
    whole design: the click worked, the DOM check could not confirm it, and
    the post may well be live right now.

    A blind retry of that is how a careful-looking account ends up posting the
    same reply twice, which is both the bot tell and the apology. facebook refuses
    to guess: the action goes needs_human with a note that says look first,
    and nothing else is attempted.
    """
    f = Facebook(tmp_path, capsys, cfg_text(
        gate_extra="hold_first_seen_author = false",
        providers_extra='    unverified = {comment = 1}\n'))
    f.setup()
    assert f.round().rc == 0
    tri = next(t for t in f.tasks() if t["order_kind"] == "triage"
               and t["author"] == "陳小美")
    gen = f.answer(tri["order_id"], verdict="ai_auto",
                   reason="問題").json["data"]["gen_order"]
    assert f.answer(gen, text="週六早上八點開始，場地開放").rc == 0

    for _ in range(4):
        f.round("--no-scout")
        if any(d["status"] == "needs_human" for d in f.drafts()):
            break
    held = [d for d in f.drafts() if d["status"] == "needs_human"]
    assert held, f.drafts()
    note = held[0]["note"] or ""
    assert "double-post" in note or "not verifiable" in note, note
    row = f.actions()[0]
    assert row["status"] == "needs_human", row
    assert int(row["attempts"]) <= 1, (
        "no second attempt: the reply may already be on Facebook, and the "
        "second one is the one nobody asked for")
    assert f.audit('"event": "needs_human"') >= 1
    assert f.audit('"event": "retry"') == 0, (
        "an unverifiable send must not enter the retry ladder")
    assert not f.spool(), "unverified is not `sent` — claiming it would be " \
                          "the lie that a checkpoint later makes unforgivable"
