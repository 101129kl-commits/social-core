"""Test harness: the real CLI, in-process, against a throwaway deployment.

Every acceptance check goes through soc.core.cli.main() (never through internals),
because what has to be true is that the commands work — not that the objects
they build look nice. The `fake` provider stands in for Facebook, so the
suite is offline, deterministic and fast; the browser/API providers are
covered by `fb2 doctor`, which is also offline (structure, capabilities,
selectors, secrets). Pacing knobs are scaled down (0.05s median instead of
1500s) so a 22-send pacing run costs about a second of wall time while the
*shape* under test — log-normal gaps with a heavy tail — stays the same.
"""

import json
import sqlite3 as _sql
from pathlib import Path

import pytest

from soc.core import cli

ROOT = Path(__file__).resolve().parents[1]
FIX = "tests/fixtures/events.jsonl"
SCRAPER = "tests/fixtures/scraper_rows.jsonl"

GROUP = "https://www.facebook.com/groups/1234567890/"
PAGE = "https://www.facebook.com/mom_talk/"
STAR = "https://www.facebook.com/KweilinKwt"

BASE = '''identity = "tester"
tz = "Asia/Taipei"
locale = "zh-TW"

[read]
feed = "{read_feed}"
comments = "{read_comments}"
replies = "{read_replies}"
profile = "{read_profile}"

[write]
comment = "{write_comment}"
reply = "{write_reply}"
post = "{write_post}"
react = "{write_react}"
{write_extra}

[providers.fake]
events_file = "{events}"
{providers_extra}

[[providers.fake.replies]]
author = "林大明"
text = "@tester 週六見,記得帶水果"
url = "https://www.facebook.com/tester"
time_label = "2 分鐘前"

[limits]
median_gap_s = {median_gap_s}
gap_sigma = {gap_sigma}
gap_floor_s = {gap_floor_s}
hourly_soft_cap = {hourly_soft_cap}
daily_comment_cap = {daily_comment_cap}
active_hours = "00:00-23:59"
weekend_rest = false
react_mix_rate = {react_mix_rate}
{limits_extra}

[read_budget]
daily_fetch_cap = {fetch_cap}
median_gap_s = 0
gap_sigma = 0.5
floor_s = 0

[scout]
patrol_median_s = 3600
gap_sigma = 0.4
floor_s = 1
active_hours = "00:00-23:59"
inter_fetch_s = "0-0"
{scout_extra}

[gate]
max_auto_len = 40
max_draft_len = 60
research_after_seen = {research_after_seen}
{gate_extra}

[notify]
provider = "json"
merge_after = {merge_after}
max_per_min = 99
{notify_extra}

[digest]
hour = 0
enabled = false

[work]
max_send_attempts = 2
stale_claim_h = 4.0
refusal_attempts = 3
{work_extra}
{tables_extra}
{rules_extra}
'''


def cfg_text(events=FIX, fetch_cap=20, median_gap_s="0.05", gap_sigma="0.9",
             gap_floor_s="0.01", hourly_soft_cap="99", daily_comment_cap="40",
             react_mix_rate="0.15", research_after_seen="2",
             merge_after="4", read_feed="fake", read_comments="fake",
             read_replies="fake", read_profile="fake", write_comment="fake",
             write_reply="fake", write_post="fake", write_react="fake",
             write_extra="",
             providers_extra="", limits_extra="", scout_extra="",
             gate_extra="", notify_extra="", work_extra="", rules_extra="",
             tables_extra=""):
    return BASE.format(
        events=events, fetch_cap=fetch_cap, median_gap_s=median_gap_s,
        gap_sigma=gap_sigma, gap_floor_s=gap_floor_s,
        hourly_soft_cap=hourly_soft_cap, daily_comment_cap=daily_comment_cap,
        react_mix_rate=react_mix_rate,
        research_after_seen=research_after_seen, merge_after=merge_after,
        read_feed=read_feed, read_comments=read_comments,
        read_replies=read_replies, read_profile=read_profile,
        write_comment=write_comment, write_reply=write_reply,
        write_post=write_post, write_react=write_react,
        write_extra=write_extra, providers_extra=providers_extra,
        limits_extra=limits_extra, scout_extra=scout_extra,
        gate_extra=gate_extra, notify_extra=notify_extra,
        work_extra=work_extra, rules_extra=rules_extra,
        tables_extra=tables_extra)


class Res:
    def __init__(self, rc, out, err):
        self.rc = rc
        self.out = out
        self.err = err

    @property
    def json(self):
        return json.loads(self.out)

    def __repr__(self):
        return f"rc={self.rc}\n--- stdout ---\n{self.out}--- stderr ---\n{self.err}"


class Fb2:
    """One throwaway deployment; every call is a real `fb2 ...` invocation."""

    def __init__(self, tmp_path, capsys, text):
        self.tmp = tmp_path
        self.home = tmp_path / "deploy"
        self.home.mkdir(parents=True, exist_ok=True)
        self.config = self.home / "config.toml"
        self.config.write_text(text, encoding="utf-8")
        self.state = self.home / "state"
        self.capsys = capsys
        self.text = text

    def __call__(self, *args, json=False):
        argv = ["--config", str(self.config), "--state", str(self.state)]
        argv += [str(a) for a in args]
        if json:
            argv.append("--json")
        try:
            rc = cli.main(argv) or 0
        except SystemExit as e:            # fb2's loud failures: rc + one line
            rc = e.code if isinstance(e.code, int) else 1
        return Res(int(rc), *self.capsys.readouterr())

    # -- conveniences a round needs ----------------------------------------
    def setup(self, persona="gentle_auntie", scope=(GROUP, PAGE, STAR),
              consent=True, note="test harness: settings read and agreed to"):
        """A deployment an operator would actually run.

        `consent=True` is here because the production default is that nothing
        leaves the machine until somebody agrees to the settings that would
        send it: a harness that wants real sends has to say so, exactly like a
        person would. The consent scenarios are the ones that pass
        `consent=False`, and they assert the opposite: patrol, drafts and the
        queue all happen, and the wire stays empty.
        """
        assert self("init").rc == 0, self
        if persona:
            assert self("persona", "use", persona).rc == 0
        for url in scope:
            assert self("scope", "add", url).rc == 0
        if consent:
            r = self("consent", "grant", "--note", note, json=True)
            assert r.rc == 0, r
            assert r.json["hash"], r
        return self

    def tasks(self, kind=None):
        r = self("tasks", *(["--kind", kind] if kind else []), json=True)
        assert r.rc == 0, r
        return r.json["tasks"]

    def task(self, kind=None):
        rows = self.tasks(kind)
        return rows[0] if rows else None

    def answer(self, order_id, **kw):
        flags = []
        for key, val in kw.items():
            flags += [f"--{key.replace('_', '-')}", str(val)]
        return self("answer", order_id, *flags, json=True)

    def round(self, *extra):
        return self("step", *extra, json=True)

    def triage_orders(self):
        """One patrol, then only the triage orders it opened.

        `round()` runs first and is asserted, so a round that failed stays a
        failed round instead of becoming an empty list that some later assertion
        blames for its own expectations.
        """
        r = self.round()
        assert r.rc == 0, r
        return [t for t in self.tasks() if t["order_kind"] == "triage"]

    def answer_thread(self, tri, text, reason="公投話題"):
        """Verdict one thread, hand the writer this text, report what the pipeline
        made of it: `(result, gen_order_id)`, or `(None, None)` when the policy
        routed that thread away from the writer.

        The `None` matters: some fixture authors are seeded notables, and a
        confirmed notable never gets an auto reply whatever the model predicted —
        so a test that assumed every triage order opens a gen order would be
        asserting that the policy is not working, and would fail in a way that
        looks like the thing under test's fault.

        This lived in tests/test_gate_block.py (④). ⑤ moved it into the harness
        because the next file that drives a cycle wants exactly the same answer,
        and two copies of "how do you get one answerable thread out of a running
        deployment" is how two files start disagreeing about it — the argument ⑤
        makes for the output printer, applied to the harness.
        """
        r = self.answer(tri["order_id"], verdict="ai_auto", reason=reason)
        gen = ((r.json or {}).get("data") or {}).get("gen_order")
        if not gen:
            return None, None
        return self.answer(gen, text=text), gen

    def answer_first(self, text):
        """One text, on the first thread the policy lets the writer answer.

        The loop is not decoration: whether a given triage order opens a gen order
        is a policy answer, so a test that took `tasks()[0]` and answered it would
        be asserting the policy away rather than testing what it came to look at —
        and would fail as a gate failure when the cause is a notable hold.
        """
        for tri in self.triage_orders():
            res, gen = self.answer_thread(tri, text)
            if res is not None:
                return res, gen
        raise AssertionError(f"no thread the writer may answer: "
                             f"{self.tasks()}")

    def status(self):
        r = self("status", json=True)
        assert r.rc == 0, r
        return r.json

    def pending(self):
        r = self("pending", json=True)
        assert r.rc == 0, r
        return r.json["pending"]

    def notifications(self):
        return self.status()["unacknowledged"]

    def drafts(self):
        """Raw draft rows straight from the one database."""
        import sqlite3
        db = self.state / "fb2.db"
        con = sqlite3.connect(str(db))
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM drafts ORDER BY id")]
        con.close()
        return rows

    # ------------------------------------------------- direct state inspection
    def db(self):
        """A sqlite3 connection on the one database, row_factory=Row. Tests
        peek at reality instead of trusting the CLI's echo."""
        if getattr(self, "_con", None) is None:
            self._con = _sql.connect(str(self.state / "fb2.db"))
            self._con.row_factory = _sql.Row
        return self._con

    def json(self, *args):
        """Call the CLI with --json and hand back the parsed payload. The
        tests talk to the tool the way an agent does; nothing internal."""
        return self(*args, json=True).json

    def _fresh_read(self):
        """End the harness connection's read snapshot before reading it.

        sqlite in WAL mode hands a long-lived connection the snapshot of its
        last transaction. The CLI commits through its own connection, so
        `spool()`/`actions()` on this one would keep reporting the database as
        it looked the last time the test wrote through here — an assertion about
        "what has gone out" quietly becoming an assertion about the past. A
        commit ends the read transaction, and the next SELECT sees current
        truth. `pending()` already dodged this by opening a fresh connection.
        """
        self.db().commit()

    def spool(self):
        """What actually went out, in send order: the fake provider has no
        network, so the action rows are the record of the wire."""
        self._fresh_read()
        rows = self.db().execute(
            "SELECT * FROM actions WHERE status='done' ORDER BY id").fetchall()
        out = []
        for r in rows:
            payload = json.loads(r["payload"] or "{}") if "payload" in r.keys() else {}
            out.append({"kind": payload.get("kind"), "text": payload.get("text"),
                        "url": payload.get("url"), "external_id": payload.get("external_id"),
                        "result": (r["result"] if "result" in r.keys() else "") or "",
                        "ref": (r["ref"] if "ref" in r.keys() else "") or ""})
        return out

    def audit(self, needle):
        """Count lines mentioning `needle` in the two append-only streams —
        the proof that the pipeline ran, not just that a status changed."""
        hits, total = 0, ""
        for name in ("audit.jsonl", "work.jsonl"):
            path = self.state / name
            if path.exists():
                total += path.read_text(encoding="utf-8", errors="replace")
        hits = sum(1 for line in total.splitlines() if needle in line)
        return hits

    def actions(self):
        import sqlite3
        con = sqlite3.connect(str(self.state / "fb2.db"))
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM actions ORDER BY id")]
        con.close()
        return rows


@pytest.fixture
def fb(tmp_path, capsys):
    return Fb2(tmp_path, capsys, cfg_text())


@pytest.fixture
def live(tmp_path, capsys):
    """A deployment that is initialised, with a persona and a scope."""
    f = Fb2(tmp_path, capsys, cfg_text())
    f.setup()
    return f


@pytest.fixture
def live_no_first_seen(tmp_path, capsys):
    """Same, but first contact with a stranger may auto-send (so the happy
    path can be exercised without also testing the first-seen rule)."""
    f = Fb2(tmp_path, capsys,
            cfg_text(gate_extra="hold_first_seen_author = false"))
    f.setup()
    return f
