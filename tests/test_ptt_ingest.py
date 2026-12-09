"""M1-b: a PTT deployment ingests, offline, through its own pack.

Nothing here reaches the network, and nothing here needs a PTT account: the
rows come from `tests/fixtures/ptt_rows.jsonl` in the shapes PyPtt hands back,
and `ptt_file` turns them into events. Two harness facts this file depends on,
both learned the hard way (see `state/probe_ptt_ingest.py`):

  * `SOC_HOME` moves state/ and data/, NOT the config file. `tests/conftest.py
    ::Facebook` passes `--config`, which is why a deployment here really speaks with
    the platform it names. Without it the CLI reads the repo's own config, and
    a PTT deployment quietly answers with Facebook's container grammar while
    its own state sits in the temp home: a green run that exercised the wrong
    platform. `status`'s `platform.source` is the tell, and check #1 asserts it.
  * A provider resolves a file path against the DEPLOYMENT home, not the repo
    root, so the fixture path below is absolute.

Each check says which promise it pins, and several pin the *absence* of a way
this could look fine while being wrong. The smoke that found the first of them
lives at `state/probe_ptt_ingest.py` — gitignored on purpose, because it is a
probe and not a check; the lessons it produced are recorded below so they do
not depend on that file still existing.
"""

import json
import sys
import sqlite3
from pathlib import Path

import pytest

from conftest import Facebook, cfg_text
from soc.core import packs as packs_mod, providers as providers_mod

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = (ROOT / "tests" / "fixtures" / "ptt_rows.jsonl").as_posix()
SPEC = "soc.platforms.ptt.read.file_import:PttFileReader"
PACK_SPEC = "soc.platforms.ptt:Pack"
PTT_TABLES = '[platform]\nid = "ptt"\n'
BOARD = "board/gossiping"


@pytest.fixture(autouse=True)
def _wired(monkeypatch):
    """Every check in this module gets the reader and the pack registered, and
    the registration is undone afterwards. Three checks build a reader directly
    without a deployment, so a patch that lived only on the deployment fixture
    left them asking for a provider that was never registered — which is
    exactly what happened when this file was first written, and it arrived as
    "unknown read provider" rather than as a quiet pass.

    Both registrations are done by hand here on purpose: this box reads
    entry-point metadata from a stale egg-info, so a fresh `soc.readers` line
    in pyproject.toml stays invisible to the in-process registry until that
    metadata regenerates. The installed distribution's own wiring is a separate
    check, which reads the file instead of trusting BUILTIN.
    """
    monkeypatch.setitem(providers_mod.BUILTIN["read"], "ptt_file", SPEC)
    packs_mod.register("ptt", PACK_SPEC, replace=True)
    yield
    packs_mod.unregister("ptt")


@pytest.fixture
def ptt(tmp_path, capsys):
    """One throwaway PTT deployment, wired to the fixture rows.

    The knobs are the shipped ones — nothing here loosens a number. Making the
    board due for a second patrol is done where the due-check actually lives
    (see `_patrol`), because `[scout]` knobs cannot be re-declared inside the
    same table: `cfg_text`'s `scout_extra` hook appends inside `[scout]`, and
    TOML answers a repeated key with "Cannot overwrite a value", which fails
    the whole config load rather than just that hook — every call in the
    deployment then returns rc 1 with a parse message, which is what happened
    when this file first tried to shorten the patrol interval that way.
    """
    f = Facebook(tmp_path, capsys, cfg_text(
        read_feed="ptt_file", read_comments="ptt_file",
        providers_extra=f'[providers.ptt_file]\nfile = "{FIXTURE}"\n',
        tables_extra=PTT_TABLES))
    f("init", json=True)
    r = f("scope", "add", "gossiping")
    assert r.rc == 0, r.err
    # The tell that this deployment really is PTT and not the repo's own
    # facebook config wearing a PTT folder: `scope add` answers with the pack's
    # grammar, not with Facebook's prefixes. (`Res` carries rc/out/err and a
    # json property — there is no `.text`, and reading one invented the field
    # name, which showed up as an AttributeError in every deployment check.)
    assert "board/gossiping" in r.out, (
        "scope add did not use the PTT container grammar: " + r.out[:200])
    yield f


def _rows(f):
    """Events in this deployment, read from its own database.

    The path comes from `config.load(f.config, state=f.state)`, mirroring the
    two flags `tests/conftest.py::Facebook` passes (`--config` and `--state`), not
    from a guess. Reading only the config file — or only `SOC_HOME` — resolves
    a database the CLI never wrote to: the query then returns nothing and every
    event check passes vacuously, which is how these four checks failed the
    first time they ran against a deployment that had plainly stored rows.
    """
    from soc.core import config as config_mod
    cfg = config_mod.load(f.config, state=f.state)
    con = sqlite3.connect(str(cfg.paths.db))
    try:
        got = con.execute(
            "select c.key, e.kind, e.author, e.external_id, e.text, e.ts "
            "from events e join containers c on c.id = e.container_id "
            "order by e.id").fetchall()
    finally:
        con.close()
    return got


def _patrol(f):
    """One round, plus proof that the round really patrolled.

    The board is made due first, because `scout._due()` compares against the
    real wall clock (`time.time()`), not the harness clock the queue and pacer
    use — so a second `step` straight after the first skips the container as
    not-yet-due, the event count sits still by itself, and a re-patrol check
    would pass without ever having looked at the board twice. Zeroing
    `next_patrol_at` in this deployment's own database is the smallest honest
    way to ask for that second look. A `step` that skipped everything still
    answers rc 0, so the patrol list is asserted, not assumed.
    """
    from soc.core import config as config_mod
    cfg = config_mod.load(f.config, state=f.state)
    con = sqlite3.connect(str(cfg.paths.db))
    try:
        con.execute("update containers set next_patrol_at = 0")
        con.commit()
    finally:
        con.close()
    r = f("--no-send", "step", "--json")
    assert r.rc == 0, r.err
    body = r.json or {}
    scout = body.get("scout") or body.get("data", {}).get("scout") or {}
    pat = scout.get("patrolled") or []
    assert pat, (
        f"the round patrolled nothing at all: {json.dumps(body)[:200]}")
    return pat


def test_a_board_patrol_lands_in_the_boards_own_container(ptt):
    """The ingest promise, stated where it can be seen: a PTT board's articles
    become events filed under `board/gossiping` — never under a Facebook-style
    `page/…`, and never under the article id (`other/aid:…` is a place a scope
    can name but a patrol cannot live in)."""
    _patrol(ptt)
    got = _rows(ptt)
    posts = [g for g in got if g[1] == "post"]
    assert [g[0] for g in got] and all(g[0] == BOARD for g in got), (
        "some event landed outside the board container: "
        f"{[(g[0], g[2]) for g in got]}")
    assert len(posts) == 4, f"expected 4 articles, got {len(posts)}"
    assert all(not g[3].startswith("other/aid:") for g in got), got
    # The four fixture articles are distinct rows with distinct ids; a mapping
    # that dropped the id would file them as one event and this would fail.
    assert len({g[3] for g in posts}) == 4, [g[3] for g in posts]


def test_the_status_says_which_platform_is_in_force(ptt):
    """`status` has to report the pack in force and where the choice came from,
    because every other check here rides on that being true. An id whose
    `source` is "default" means the deployment never read the file that names
    it — which is how the first smoke of this milestone passed while actually
    running Facebook's grammar."""
    r = ptt("status", json=True)
    assert r.rc in (0, 1), r.err
    body = r.json
    plat = body.get("data", body).get("platform") or {}
    assert plat.get("id") == "ptt", plat
    assert plat.get("source") == "config", plat
    assert plat.get("ok") is True, plat


def test_a_second_patrol_invents_no_work(ptt):
    """Re-patrolling the same board must not double the work. The dedup that
    carries this promise is `state.add_event`'s key
    `kind|external_id_or_url|author|text[:120]` — the provider's paging only
    resumes within one file read, and a patrol never passes a cursor at all
    (`scout._patrol_container` always calls `read_feed` with `cursor=None`), so
    the second round here is what proves the dedup, not the paging."""
    _patrol(ptt)
    first = len(_rows(ptt))
    second = _patrol(ptt)
    again = _rows(ptt)
    seen = [p for p in second if p.get("rows")]
    assert seen, f"the re-patrol never looked at the board: {second}"
    assert all(p.get("new") == 0 for p in seen), (
        f"the re-patrol invented work: {second}")
    assert len(again) == first, (
        f"a re-patrol grew the store {first} -> {len(again)}: "
        f"{[(g[2], g[3]) for g in again]}")
    assert first >= 4, f"first patrol stored too little to prove anything: {first}"


def test_the_same_hand_twelve_minutes_apart_stays_two_pushes():
    """The mapping earns its keep, shown by A/B. PTT displays two pushes by
    one author with one message as two pushes; rowmap, left alone, would give
    both rows either an empty id (a push row that carries an aid but no url) or
    the ARTICLE's id pulled out of the url — and either way `add_event`'s dedup
    key merges the second into the first, silently, so the board reads as it
    did before. Same fixture rows, mapped two ways: the pack's own id keeps
    them apart, rowmap's does not."""
    raw = [json.loads(ln) for ln in Path(FIXTURE).read_text(
        encoding="utf-8").splitlines() if ln.strip() and not
        ln.startswith("#")]
    pair = [r for r in raw if r.get("kind") == "push"
            and r.get("author") == "老王"]
    assert len(pair) == 2, f"fixture lost its repeat pair: {len(pair)}"
    ctx = _ctx_for(Facebook, None)
    reader = _build_reader(ctx)
    mine = [reader._map(r)[0] for r in pair]
    assert mine[0]["external_id"] != mine[1]["external_id"], (
        "the pack's push id does not separate two minutes apart: "
        f"{[m['external_id'] for m in mine]}")
    from soc.core.providers.rowmap import to_canonical_many
    naive = to_canonical_many(pair, kind="comment", pack=_ptt_pack())
    ids = {n["external_id"] for n in naive}
    assert len(ids) <= 1, (
        "rowmap already separates them, so this file's mapping is not what "
        f"the promise rests on: {ids}")


def test_a_row_with_no_board_is_named_not_filied(ptt):
    """A push with no board cannot be placed. It must not be silently dropped
    (nobody would know it existed) and must not be kept in the feed
    (`scout._patrol_container` files every row under the container it is
    patrolling and never consults the row's own container, so it would hang on
    whichever board was next in line). It is named through `health()` instead,
    and one unreadable row must not break the round."""
    r = ptt("--no-send", "step", "--json")
    assert r.rc == 0, r.err
    assert all("no board" not in (g[4] or "") for g in _rows(ptt)), (
        "the board-less push was filed as an event and lost its evidence")
    hr = _health(ptt)
    pro = hr["ptt_file"]["problems"]
    assert any("carries no board" in p for p in pro), pro
    assert hr["ptt_file"]["ok"] is False, hr["ptt_file"]
    assert _patrol(ptt) and len([g for g in _rows(ptt)
                                 if "沒有板" in (g[4] or "")]) == 0


def test_the_provider_resumes_exactly_where_it_stopped():
    """Paging, at the seam where it is actually true: calling the provider
    again with the cursor it returned continues, with no overlap and no gap.
    This is the provider's promise, NOT the patrol's — the scout never passes a
    cursor — and the distinction matters, because a test that believed the
    second reading would be proving something that never happens."""
    reader = _build_reader(_ctx_for(Facebook, None))
    target = _target(BOARD)
    first, cur = reader.read_feed(target, limit=2, cursor=None)
    assert len(first) == 2 and cur, (len(first), cur)
    second, cur2 = reader.read_feed(target, limit=2, cursor=cur)
    assert second and cur2 == "", (len(second), cur2)
    ids = [r["external_id"] for r in first + second]
    assert len(ids) == len(set(ids)), ids
    all_rows, _ = reader.read_feed(target, limit=99, cursor=None)
    assert [r["external_id"] for r in first + second] == \
        [r["external_id"] for r in all_rows], ids


def test_a_push_row_carries_the_push_not_its_article():
    """`content` means nothing to rowmap, so a push mapped by someone else's
    rules loses its text and keeps only the article's. The row the operator
    reads has to be the push itself, with its own author and push type."""
    reader = _build_reader(_ctx_for(Facebook, None))
    rows = reader.read_comments(_target(
        BOARD, external_id="m.1700000000.a12.a0f.html"), limit=10)
    assert rows, "no pushes matched the article"
    texts = [r["text"] for r in rows]
    assert "支持,我帶水果" in texts and "噓一下" in texts, texts
    assert not any("有沒有人要一起" in t for t in texts), texts
    assert {r["author"] for r in rows} >= {"老王", "Alice", "陳㑮明"}, rows
    assert all(r["kind"] == "comment" for r in rows), rows


def test_an_article_row_is_dated_by_its_own_id(ptt):
    """A PTT push row's only reliable date is the epoch inside the article id
    (`M.<unix>.<hex>.<rank>.html`); a clock label like "10:31" has no date, so
    a window computed from the label would be wrong in a way that looks
    plausible. The article rows here must carry that epoch, not 1970."""
    _patrol(ptt)
    ts = {g[3]: g[5] for g in _rows(ptt) if g[1] == "post"}
    assert ts, "no article rows to date"
    assert all(t > 1_500_000_000 for t in ts.values()), ts


def test_the_reader_claims_only_what_it_can_answer(ptt, monkeypatch):
    """A PTT "who pushed on my article" list needs a logged-in session, and a
    user lookup does too. `ptt_file` therefore claims feed and comments only:
    binding `replies` to it must become a visible finding, never a quiet
    fallback to whichever provider happens to be installed (the core's
    no-substitution rule)."""
    reader = _build_reader(_ctx_for(Facebook, None))
    assert reader.capabilities() == {"feed", "comments"}, reader.capabilities()
    from soc.core.providers.base import ProviderError
    with pytest.raises(ProviderError):
        reader.read_replies(limit=5)
    with pytest.raises(ProviderError):
        reader.read_profile(_target("user/x"))
    hr = _health(ptt)
    assert hr["ptt_file"]["purposes"] == ["feed", "comments"], hr["ptt_file"]
    assert hr["fake"]["purposes"] == ["replies", "profile"], hr["fake"]


def test_this_path_never_imports_pyptt(ptt):
    """The offline reader must not need the optional extra. If a module-level
    `import PyPtt` crept in, every one of these checks would pass on this box
    (PyPtt is installed here) and fail on a box without it — so what is
    asserted is that the ingest path never touched it at all.

    The assertion measures the patrol rather than the whole process. The first
    version asserted `"PyPtt" not in sys.modules`, which made this check depend on
    what some other test file had imported first — a fact about test order, not
    about the code under test — and it went red in M1-c once the write-side tests
    began importing a module that itself pulls PyPtt. What the promise really says
    is narrower and stronger: this patrol never reached for PyPtt, whatever else
    the process has already done.
    """
    before = set(sys.modules)
    _patrol(ptt)
    grown = sorted(m for m in set(sys.modules) - before
                   if m.lower().startswith("pyptt"))
    assert not grown, ("the ingest path pulled PyPtt into this process: "
                       + ", ".join(grown))


def test_the_reader_is_registered_and_the_core_still_blind(monkeypatch):
    """Two facts kept apart on purpose. `pyproject.toml` legitimately names the
    reader under `soc.readers` — a registration is not the core learning a
    platform. What must stay true is that no executable string in `soc/core/`
    names this reader: otherwise the core would know PTT's read side by name
    and the pack boundary would be decorative. The registration is checked in
    the file, not through the registry, because this box reads entry-point
    metadata from a stale egg-info — a green BUILTIN path would not prove the
    installed distribution is wired up."""
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert f'ptt_file = "{SPEC}"' in text, "pyproject lost the reader line"
    offenders = []
    for p in sorted((ROOT / "soc" / "core").rglob("*.py")):
        tree = _ast.parse(p.read_text(encoding="utf-8"))
        for node in _ast.walk(tree):
            if isinstance(node, _ast.Constant) and isinstance(node.value, str):
                if "ptt_file" in node.value:
                    offenders.append(f"{p.relative_to(ROOT)}:{node.lineno}")
    assert not offenders, (
        "the core names the PTT reader, so the pack boundary is decorative: "
        + ", ".join(offenders))


# ------------------------------------------------------------------ helpers
def _ctx_for(_f_cls, home):
    """A provider Ctx for a reader pointed at the fixture."""
    from soc.core.providers.base import Ctx
    return Ctx(identity="tester", kind="read", name="ptt_file",
               opts={"file": FIXTURE}, secrets={}, paths=None, limits=None,
               kv=None, tz="Asia/Taipei")


def _build_reader(ctx):
    return providers_mod.build("read", "ptt_file", ctx)


def _target(container, external_id="", url=""):
    from soc.core.providers.base import Target
    return Target(url=url, external_id=external_id, container=container)


def _ptt_pack():
    return packs_mod.resolve("ptt")


def _health(f):
    from soc.core import config as config_mod, readers as readers_mod, state
    cfg = config_mod.load(f.config, state=f.state)
    st = state.State(cfg.paths.db, tz=cfg.tz, platform=cfg.platform)
    try:
        return readers_mod.Readers(cfg, st).health()
    finally:
        st.close()


_ast = __import__("ast")
