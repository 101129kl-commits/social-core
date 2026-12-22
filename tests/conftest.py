"""Test harness: the real CLI, in-process, against a throwaway deployment.

Every acceptance check goes through soc.core.cli.main() (never through internals),
because what has to be true is that the commands work — not that the objects
they build look nice. The `fake` provider stands in for Facebook, so the
suite is offline, deterministic and fast; the browser/API providers are
covered by `facebook doctor`, which is also offline (structure, capabilities,
selectors, secrets). Pacing knobs are scaled down (0.05s median instead of
1500s) so a 22-send pacing run costs about a second of wall time while the
*shape* under test — log-normal gaps with a heavy tail — stays the same.
"""

import inspect
import json
import os
import sqlite3 as _sql
import time
from pathlib import Path

import pytest

from soc.core import cli
from soc.core import pacer as pacer_mod
from soc.core.shared.queue import runner as runner_mod

ROOT = Path(__file__).resolve().parents[1]
FIX = "tests/fixtures/events.jsonl"
SCRAPER = "tests/fixtures/scraper_rows.jsonl"


# ------------------------------------------------------------------ the clock
class HarnessClock:
    """The pacer's timeline: the wall clock plus an offset only the harness moves.

    `time()` is `time.time() + offset`, so a module that never calls `advance()`
    sees exactly the wall clock it always saw — the patch is a door, not a new
    tempo. Advancing costs nothing, which is the whole point: it is the harness
    saying "the agent came back N seconds later", and the only way a check can
    watch a pacer gap (1500 s median in `config/config.toml`) without spending a
    wall clock waiting for one.
    """

    def __init__(self, wall=time.time):
        self._wall = wall
        self._offset = 0.0

    def time(self):
        return self._wall() + self._offset

    def advance(self, seconds):
        self._offset += float(seconds)
        return self._offset

    @property
    def offset(self):
        return self._offset


class ModuleClock:
    """Stands in for the `time` module inside exactly one module: `time()`
    answers on the harness clock and every other name (`sleep`, `monotonic`,
    `strftime`, ...) keeps answering from the real module.

    Patching the stdlib `time` module would move the clock under pytest, capsys,
    sqlite and every other timer in the process. Patching this object, on the one
    module that decides when an action may leave the queue, moves the clock for
    the queue and nothing else.
    """

    def __init__(self, clock, real=time):
        self.clock = clock
        self._real = real

    def time(self):
        return self.clock.time()

    def __getattr__(self, name):
        return getattr(self._real, name)


def pace_advance(pace_until, now, floor_s=1.0, cap_s=120.0, margin_s=0.25):
    """How much pacer clock the next round gets handed, and why these bounds.

    `pace_until` is the gate the *previous* round already reported: `facebook step
    --json` embeds the pacer snapshot in its `drain` block, so picking the wait
    from it costs no extra verb call. What that buys is the promise these wait
    helpers now make: the check waits until the **pacer's own clock** says the
    gap passed, not until this machine happened to be fast enough — which is
    what a round budget dressed up as (docs/KNOWN-FLAKINESS.md §5).

      * `pace_until == 0`: no gate has ever been set (the first send of a
        deployment, or a rehearsal round), so a small fixed step is all it needs;
      * `margin_s` past the deadline is what "the gap is over" has to mean, so a
        round landing exactly on the instant is not read as a pass;
      * `floor_s` is the minimum a due-but-deferred round still moves, so no
        check can stall by advancing nothing;
      * `cap_s` is the safety net: no single round jumps more than two minutes of
        pacer time, so a schedule that went pathological (a budget reschedule
        hours out) keeps spinning in rounds instead of leaping over the very gap
        the check was watching.
    """
    if not pace_until:
        return floor_s
    return min(max(floor_s, float(pace_until) - float(now) + margin_s), cap_s)


def _default_slot(fn, name):
    """Where `name`'s default lives inside `fn.__defaults__`.

    That tuple holds the defaults of only the parameters that have one, in
    order — so a hard-coded index rots the day somebody reorders a signature.
    The caller checks the slot still holds `time.time`, which turns "the seam
    moved" from a silent patch of the wrong argument into a red fixture.
    """
    params = inspect.signature(fn).parameters
    with_defaults = [n for n, p in params.items()
                     if p.default is not inspect.Parameter.empty
                     and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)]
    return with_defaults.index(name)


@pytest.fixture(scope="module", autouse=True)
def shared_ledger_off_the_machine(tmp_path_factory):
    """Keep the suite out of whoever's real `~/.soc/ledger.db`.

    Every verb opens an `App`, and an `App` registers in the shared ledger. Left
    alone, a pytest run would leave dozens of rows in the real shared file of the
    person who ran it, and their own `facebook status` would then report more
    deployments than they actually run — a side effect that outlives the run, which
    is the kind nobody traces back to a test suite. Set here rather than patched
    with `monkeypatch`, because a module-scoped fixture cannot ask for a
    function-scoped one, and the harness builds its Apps inside each test's call.
    """
    was = os.environ.get("SOC_LEDGER")
    os.environ["SOC_LEDGER"] = str(
        tmp_path_factory.mktemp("shared-ledger") / "suite.db")
    yield
    if was is None:
        os.environ.pop("SOC_LEDGER", None)
    else:
        os.environ["SOC_LEDGER"] = was


@pytest.fixture(scope="module", autouse=True)
def shared_personas_off_the_machine(tmp_path_factory):
    """The same fence for the machine-wide persona pool as for the ledger.

    `persona.preset_dirs` now reads `~/.soc/personas` in every deployment, so a
    suite run on a machine that actually uses shared personas would otherwise
    see someone else's definitions — and `persona new --shared` would write
    into them. A throwaway folder makes the tests answer about the repo, not
    about the operator's machine.
    """
    was = os.environ.get("SOC_PERSONAS")
    os.environ["SOC_PERSONAS"] = str(
        tmp_path_factory.mktemp("shared-personas") / "personas")
    yield
    if was is None:
        os.environ.pop("SOC_PERSONAS", None)
    else:
        os.environ["SOC_PERSONAS"] = was


@pytest.fixture(scope="module", autouse=True)
def shared_campaign_off_the_machine(tmp_path_factory):
    """The same fence for the shared campaign state as for the ledger.

    A deployment that declares `[campaign] id` records its sent posts as
    references in `~/.soc/campaign.db` on every round; left alone, a suite
    run would leave rows in the operator's real shared file, and their own
    `soc campaign status` would then report deployments they ran once in a
    test. Same two-step rule as the ledger, so the same fence shape.
    """
    was = os.environ.get("SOC_CAMPAIGN")
    os.environ["SOC_CAMPAIGN"] = str(
        tmp_path_factory.mktemp("shared-campaign") / "campaign.db")
    yield
    if was is None:
        os.environ.pop("SOC_CAMPAIGN", None)
    else:
        os.environ["SOC_CAMPAIGN"] = was


@pytest.fixture(scope="module", autouse=True)
def fake_clock():
    """One pacer clock per test module, installed where the queue is decided.

    Two patches, one clock:

      * `runner.time` — the module *attribute*, so a call-time read of `time.`
        inside the runner lands on the harness clock and the stdlib module is
        left alone (the harness must not own the world's clock);
      * the `now_fn` defaults both constructors froze at import time. Writing
        `def __init__(..., now_fn=time.time)` evaluates `time.time` once, while
        the module is executed, and stores the object in `__kwdefaults__` /
        `__defaults__`; patching the module attribute afterwards cannot reach
        it. In-process `facebook step` builds its `Pacer` without a `now_fn`, so the
        runner-module patch alone would leave the wall clock in charge and every
        `advance=` would change nothing anybody could observe. That is a real
        trap in this seam, not a hypothetical: it is what made an earlier draft
        of this fixture green while proving nothing.

    Undo runs at the end of the module. None of this is true of a deployment:
    production calls the same constructors with the same defaults, gets the wall
    clock, and nobody there advances anything.
    """
    clock = HarnessClock()
    mp = pytest.MonkeyPatch()
    mp.setattr(runner_mod, "time", ModuleClock(clock))
    rkw = runner_mod.Runner.__init__.__kwdefaults__
    assert rkw.get("now_fn") is time.time, \
        "Runner's now_fn default is no longer time.time: find the seam again " \
        "before patching a clock through it"
    mp.setitem(rkw, "now_fn", clock.time)
    pd = pacer_mod.Pacer.__init__.__defaults__
    slot = _default_slot(pacer_mod.Pacer.__init__, "now_fn")
    assert pd[slot] is time.time, \
        "Pacer's now_fn default is no longer time.time: find the seam again"
    mp.setattr(pacer_mod.Pacer.__init__, "__defaults__",
               pd[:slot] + (clock.time,) + pd[slot + 1:])
    yield clock
    mp.undo()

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
# tests patrol historical fixtures; shipped default is 5 days
max_age_days = 0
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


def deployment(parent, name="B", *, text=None, state=None, with_key=False):
    """Another deployment: another folder, its own config, same identity name.

    The shared ledger keys a deployment by the folder its config sits in, so
    writing two configs into one folder would report "neighbour" where there
    is none — a bug this helper's `mkdir` exists to make impossible. `text`
    defaults to the harness config so two deployments really do share an
    identity name, and only the folder tells them apart. `with_key` also
    returns the ledger key, for checks that point a registered row somewhere
    unreadable.

    Lifted here from three files that each carried a private copy: the "only
    two callers" reason for keeping it local stopped being true when the
    machine-wide ledger tests arrived (docs/DEFERRED-NEXT-ROUND.md, D8).
    """
    from soc.core import ledger as L
    from soc.core.step import App

    folder = Path(parent) / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.toml").write_text(text or cfg_text(), encoding="utf-8")
    app = App(config=str(folder / "config.toml"),
              state=str(state or (Path(parent) / f"st-{name}")))
    if with_key:
        return app, L.deployment_key(app.cfg)
    return app


def spend(app, kinds, day, *, count=1, identity=None, ts=None):
    """Put spend rows straight into `app`'s own database, not through `Budget`.

    `Budget` is the writer that owns these numbers; a check that reached the
    total through the same writer it is testing would prove less than it looks
    like. `count` rows per kind, optionally under another identity or a fixed
    timestamp, because the shared view must not claim credit for spend from a
    deployment nobody registered.
    """
    con = _sql.connect(str(app.cfg.paths.db))
    for kind in kinds:
        for _ in range(count):
            con.execute("INSERT INTO spends(identity,kind,day,ts) VALUES(?,?,?,?)",
                        (identity or app.cfg.identity, kind, day,
                         time.time() if ts is None else ts))
    con.commit()
    con.close()


def payload(body):
    """The domain payload a verb actually answered with, in any of the three
    accents (⑤). `facebook` prints a verb's dict verbatim, so `consent grant`'s
    `hash` sits at the top level; `ptt` (and the neutral `soc`) wrap everything,
    so the same field lives at `data.hash` and the top level holds
    `ok`/`command`/`meta`. Reading one accent's field path on a deployment that
    speaks another is the ⑤ hazard this repo warned about, and the version that
    bit here is the quiet one: rc 0, `ok: true`, and nothing where the reader
    looked — a consent grant that "worked" while no agreement was ever stored.

    A no-op for the voice that wraps nothing: `wraps = False` means there is no
    `command`/`verb` key in a successful answer, so facebook bodies come back
    untouched and the 130 checks that read `facebook` shapes read exactly what they
    read before. The test for "is this an envelope" names the wrapping voices'
    own keys rather than `ok`, because facebook's `answer` is a result and does print
    an `ok` key while still keeping its payload at `data`.
    """
    if not isinstance(body, dict):
        return body or {}
    wrapped = "ok" in body and ("command" in body or "verb" in body)
    if not wrapped:
        return body or {}
    return body.get("data") or {}


class Facebook:
    """One throwaway deployment; every call is a real `facebook ...` invocation."""

    def __init__(self, tmp_path, capsys, text):
        self.tmp = tmp_path
        self.home = tmp_path / "deploy"
        self.home.mkdir(parents=True, exist_ok=True)
        self.config = self.home / "config.toml"
        self.config.write_text(text, encoding="utf-8")
        self.state = self.home / "state"
        self.capsys = capsys
        self.text = text

    def __call__(self, *args, json=False, entry=None):
        """One real command line, run in-process.

        `entry` is the callable that receives argv: `cli.main` by default, or one
        of the three console-script wrappers (`cli.main_facebook` / `main_ptt` /
        `main_soc`) when a test wants the installed name rather than the module
        spelling. Passing the callable, not its name, means a wrapper that was
        never written fails right here instead of becoming an `AttributeError`
        inside some later assertion — and it keeps one copy of how a deployment is
        addressed (`--config`/`--state`, `--json`, the `SystemExit` facebook's loud
        failures raise), which is the same argument ⑤ makes against three `_show`.
        """
        argv = ["--config", str(self.config), "--state", str(self.state)]
        argv += [str(a) for a in args]
        if json:
            argv.append("--json")
        try:
            rc = (entry or cli.main)(argv) or 0
        except SystemExit as e:            # facebook's loud failures: rc + one line
            rc = e.code if isinstance(e.code, int) else 1
        return Res(int(rc), *self.capsys.readouterr())

    # -- conveniences a round needs ----------------------------------------
    @property
    def clock(self):
        """The clock this deployment's queue decides sends on, or None.

        Read off the patch itself — `runner.time` *is* the ModuleClock — rather
        than from a second handle, so a helper can never hold a clock the runner
        does not. `round(advance=...)` needs it.
        """
        return getattr(runner_mod.time, "clock", None)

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
            # Read through `payload`, not `r.json["hash"]`: a deployment whose
            # `[platform]` pack speaks PTT answers this inside PTT's envelope,
            # and the hash is at `data.hash` there. Left as a bare field path,
            # this assert is the only reason a PTT deployment could not be
            # *set up* by the harness at all — and an operator who agreed is
            # what a "the dial moved after you agreed" check needs.
            assert payload(r.json).get("hash"), \
                f"consent grant answered without a hash: {r}"
        return self

    def tasks(self, kind=None):
        r = self("tasks", *(["--kind", kind] if kind else []), json=True)
        assert r.rc == 0, r
        return payload(r.json)["tasks"]   # ⑤: whichever voice, see `payload`

    def task(self, kind=None):
        rows = self.tasks(kind)
        return rows[0] if rows else None

    def answer(self, order_id, **kw):
        flags = []
        for key, val in kw.items():
            flags += [f"--{key.replace('_', '-')}", str(val)]
        return self("answer", order_id, *flags, json=True)

    def round(self, *extra, advance=0):
        """One `facebook step`, optionally after handing the pacer some more clock.

        `advance=N` seconds is the harness saying "the operator came back N
        seconds later": the pacer's own clock jumps by N before the round runs,
        so a planned gap either elapses inside this round or the round reports
        what it is still waiting for. No wall clock is spent waiting, and no
        shipped pacing number had to shrink to make the wait short. Default 0:
        every caller that exists today gets exactly the round it always got.
        """
        if advance:
            clock = self.clock
            if clock is None:
                raise AssertionError(
                    "round(advance=) needs the module-scoped fake_clock "
                    "fixture — the queue has no harness clock to advance")
            clock.advance(advance)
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
        return payload(r.json)

    def pending(self):
        r = self("pending", json=True)
        assert r.rc == 0, r
        return payload(r.json)["pending"]

    def notifications(self):
        return self.status()["unacknowledged"]

    def drafts(self):
        """Raw draft rows straight from the one database."""
        import sqlite3
        db = self.state / "facebook.db"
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
            self._con = _sql.connect(str(self.state / "facebook.db"))
            self._con.row_factory = _sql.Row
        return self._con

    def json(self, *args):
        """Call the CLI with --json and hand back the parsed payload. The
        tests talk to the tool the way an agent does; nothing internal.

        "The payload", not "the top level of stdout": read through `payload`,
        so a caller written against an facebook shape also works on a deployment
        whose pack wraps its answers (⑤).
        """
        return payload(self(*args, json=True).json)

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
        con = sqlite3.connect(str(self.state / "facebook.db"))
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM actions ORDER BY id")]
        con.close()
        return rows


@pytest.fixture
def fb(tmp_path, capsys):
    return Facebook(tmp_path, capsys, cfg_text())


@pytest.fixture
def live(tmp_path, capsys):
    """A deployment that is initialised, with a persona and a scope."""
    f = Facebook(tmp_path, capsys, cfg_text())
    f.setup()
    return f


@pytest.fixture
def live_no_first_seen(tmp_path, capsys):
    """Same, but first contact with a stranger may auto-send (so the happy
    path can be exercised without also testing the first-seen rule)."""
    f = Facebook(tmp_path, capsys,
            cfg_text(gate_extra="hold_first_seen_author = false"))
    f.setup()
    return f
