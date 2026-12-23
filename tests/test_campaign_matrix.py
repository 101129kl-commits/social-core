"""M7.6: the matrix scaffold and the trust ladder. Pure file generation:
the matrix writes N deployment folders from the campaign definition —
persona tier, staggered active_hours and caps, staggered creation dates —
and an account younger than the ramp window stays observer-only: it does
not open gen work orders. Every check reads the files the verb wrote, not
the operator's machine (conftest fences the shared campaign db and ledger).

Every test carries its own campaign id: the fence is module-scoped, so a
shared id would leak one test's declarations into another's (the lesson
the prompt-module flake taught).
"""

import json
import re
import tomllib
from datetime import datetime, timedelta
from pathlib import Path

from conftest import FIX, Facebook, cfg_text, deployment, payload
from soc.core import cli, util
from soc.core.step import App

GROUP = "https://www.facebook.com/groups/1234567890/"


def _declare(fb, cid):
    """Declare a campaign, then own its definition: the matrix reads the
    declared volumes, so this test writes them. `campaign new` enters the
    script's first phase (quiet), which is the target the caps split."""
    assert fb("campaign", "new", cid).rc == 0, fb
    def_path = Path(fb.state) / "campaigns" / f"{cid}.toml"
    def_path.write_text(
        'ticker = "2330"\n'
        'thesis = "test campaign: the matrix splits numbers, not stories"\n'
        "volumes = { quiet = 2, rumor = 6, boom = 12, saturation = 8, "
        "retreat = 4, distribution = 6 }\n",
        encoding="utf-8")
    r = fb("consent", "grant", "--note", "joined the campaign", json=True)
    assert r.rc == 0, r
    return fb


def _run(folder, capsys, *args):
    """One real command line against a generated folder: its own config and
    its own state, addressed the way `deployment()` addresses a second
    deployment."""
    argv = ["--config", str(Path(folder) / "config.toml"),
            "--state", str(Path(folder) / "state"),
            *(str(x) for x in args), "--json"]
    try:
        rc = cli.main(argv) or 0
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else 1
    out, err = capsys.readouterr()
    return rc, out


def _matrix(fb, capsys, n, days=7):
    out_dir = Path(fb.tmp) / "matrix"
    r = fb("campaign", "matrix", "--personas", str(n), "--platform",
           "facebook", "--days", str(days), "--out", str(out_dir), json=True)
    return r, out_dir


def _today(tz="Asia/Taipei"):
    return datetime.strptime(util.day_str(None, tz), "%Y-%m-%d").date()


def test_matrix_splits_the_cap_and_staggers_creation(tmp_path, capsys,
                                                     monkeypatch):
    """The M7.6 acceptance's generation half: N folders, the ladder's tier
    split, caps that total within the machine's day cap, and creation dates
    staggered over the days instead of one narrow window (Cyabra: clustered
    registration times are themselves a tell)."""
    monkeypatch.setenv("SOC_SOFT_CAP", "30")
    f = Facebook(tmp_path, capsys, cfg_text())
    f.setup()
    _declare(f, "matx1")
    r, out_dir = _matrix(f, capsys, 8, days=7)
    assert r.rc == 0, r
    out = payload(r.json)
    assert len(out["slots"]) == 8, out
    # the ladder: one command, a quarter (at least one) amplify, the rest
    # cannon — the volume tier
    assert [s["tier"] for s in out["slots"]] == [
        "command", "amplify", "amplify", "cannon", "cannon", "cannon",
        "cannon", "cannon"], out
    # the caps split the declared phase target (quiet = 2), which fits under
    # the machine's day cap, so the total never exceeds it
    caps = [s["daily_cap"] for s in out["slots"]]
    assert sum(caps) == 2, out
    assert out["cap_total"] <= 30, out
    # creation dates: oldest first, newest today, spread over the 7 days
    created = [s["created"] for s in out["slots"]]
    today = _today()
    ages = [(today - datetime.strptime(c, "%Y-%m-%d").date()).days
            for c in created]
    assert ages == sorted(ages, reverse=True), created
    assert max(ages) <= 6 and min(ages) == 0, created
    assert len(set(created)) >= 7, created
    # every account is still inside the ramp window: none may draft yet
    assert all(s["ramp"] in ("new", "ramping") for s in out["slots"]), out
    # the wake windows are staggered, not synchronized
    assert len({s["active_hours"] for s in out["slots"]}) == 8, out
    # each folder: a config that parses with the right declaration, and a
    # byte copy of the definition so its own doctor finds it
    for s in out["slots"]:
        folder = Path(s["path"])
        data = tomllib.loads(
            (folder / "config.toml").read_text(encoding="utf-8"))
        assert data["identity"] == s["slot"], data
        assert data["platform"]["id"] == "facebook", data
        assert data["campaign"]["id"] == "matx1", data
        assert data["campaign"]["tier"] == s["tier"], data
        assert data["campaign"]["created"] == s["created"], data
        assert (folder / "state" / "campaigns" / "matx1.toml").exists()


def test_generated_deployments_pass_doctor(tmp_path, capsys):
    """The M7.6 acceptance: every generated deployment passes `doctor` on
    its own — setup, persona, scope, consent, then the full check list."""
    f = Facebook(tmp_path, capsys, cfg_text())
    f.setup()
    _declare(f, "matx2")
    r, out_dir = _matrix(f, capsys, 2, days=7)
    assert r.rc == 0, r
    out = payload(r.json)
    for s in out["slots"]:
        folder = Path(s["path"])
        assert _run(folder, capsys, "init")[0] == 0, s
        assert _run(folder, capsys, "persona", "use", "gentle_auntie")[0] == 0, s
        assert _run(folder, capsys, "scope", "add", GROUP)[0] == 0, s
        assert _run(folder, capsys, "consent", "grant", "--note",
                    "matrix slot")[0] == 0, s
        rc, out_text = _run(folder, capsys, "doctor")
        assert rc == 0, out_text
        body = json.loads(out_text)
        body = body.get("data") or body
        assert body["ok"] is True, body["problems"]
        assert len(body["checks"]) == 30, body


def test_ramping_deployments_stay_out_of_gen_orders(tmp_path, capsys):
    """The M7.6 acceptance's ladder half: an account inside the ramp window
    is observer-only — a triage verdict the policy lets through does not
    open a gen work order — and promoting it by backdating `created` (the
    one lever law 1 allows) is what opens the gen order."""
    f = Facebook(tmp_path, capsys, cfg_text())
    f.setup()
    _declare(f, "matx3")
    r, out_dir = _matrix(f, capsys, 1, days=7)
    assert r.rc == 0, r
    slot = Path(payload(r.json)["slots"][0]["path"])
    # rehearsal adaptations the harness config makes too (BASE's all-day
    # windows and zero inter-fetch): the fixture feed and a scout window
    # that does not depend on the hour the test runs at
    cfg_path = slot / "config.toml"
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8")
        + f'\n[providers.fake]\nevents_file = "{FIX}"\n'
        + '\n[scout]\nactive_hours = "00:00-23:59"\ninter_fetch_s = "0-0"\n',
        encoding="utf-8")
    assert _run(slot, capsys, "init")[0] == 0
    assert _run(slot, capsys, "persona", "use", "gentle_auntie")[0] == 0
    assert _run(slot, capsys, "scope", "add", GROUP)[0] == 0
    assert _run(slot, capsys, "consent", "grant", "--note", "slot")[0] == 0
    assert _run(slot, capsys, "step")[0] == 0
    rc, tasks_out = _run(slot, capsys, "tasks")
    assert rc == 0, tasks_out
    tris = [t for t in payload(json.loads(tasks_out))["tasks"]
            if t["order_kind"] == "triage"]
    assert tris, tasks_out

    # ramping: the first thread the policy lets the writer answer stays
    # observer-only — the answer names the ramp and opens no gen order
    ramp_seen = False
    for t in tris:
        rc, out_text = _run(slot, capsys, "answer", t["order_id"],
                            "--verdict", "ai_auto", "--reason", "test")
        assert rc == 0, out_text
        body = (json.loads(out_text) or {}).get("data") or {}
        if body.get("verdict") == "ai_auto" and not body.get("policy_hit"):
            assert body.get("ramp") in ("new", "ramping"), body
            assert "gen_order" not in body, body
            ramp_seen = True
            break
    assert ramp_seen, f"no thread the policy let through: {tasks_out}"

    # promote by backdating `created`: the same deployment now drafts
    old = (_today() - timedelta(days=10)).isoformat()
    cfg_path.write_text(
        re.sub(r'created = "[^"]+"', f'created = "{old}"',
               cfg_path.read_text(encoding="utf-8")),
        encoding="utf-8")
    gen_seen = False
    for t in tris:
        rc, out_text = _run(slot, capsys, "answer", t["order_id"],
                            "--verdict", "ai_auto", "--reason", "test")
        assert rc == 0, out_text
        body = (json.loads(out_text) or {}).get("data") or {}
        if body.get("verdict") == "ai_auto" and not body.get("policy_hit"):
            assert body.get("gen_order"), body
            gen_seen = True
            break
    assert gen_seen, f"no thread opened a gen order after promotion: {tasks_out}"


def test_existing_deployments_are_untouched(tmp_path, capsys):
    """The M7.6 acceptance: generating the matrix changes nothing that was
    already running — the neighbour's config and the caller's own config
    stay byte-identical, and the folders land somewhere else entirely."""
    f = Facebook(tmp_path, capsys, cfg_text())
    f.setup()
    _declare(f, "matx4")
    deployment(tmp_path, "neighbour")
    before_b = (tmp_path / "neighbour" / "config.toml").read_bytes()
    before_f = f.config.read_bytes()
    r, out_dir = _matrix(f, capsys, 3, days=7)
    assert r.rc == 0, r
    assert (tmp_path / "neighbour" / "config.toml").read_bytes() == before_b
    assert f.config.read_bytes() == before_f
    assert out_dir.is_dir() and (out_dir / "matx4-01").is_dir(), out


def test_rerun_keeps_existing_folders_byte_identical(tmp_path, capsys):
    """A re-run adds the missing slots and keeps the ones that are already
    there byte-for-byte: the matrix never edits a deployment that exists."""
    f = Facebook(tmp_path, capsys, cfg_text())
    f.setup()
    _declare(f, "matx5")
    r1, out_dir = _matrix(f, capsys, 3, days=7)
    assert r1.rc == 0, r1
    before = {p: p.read_bytes()
              for p in sorted(out_dir.rglob("*")) if p.is_file()}
    r2, _ = _matrix(f, capsys, 3, days=7)
    assert r2.rc == 0, r2
    after = {p: p.read_bytes()
             for p in sorted(out_dir.rglob("*")) if p.is_file()}
    assert before == after
    out = payload(r2.json)
    assert all(s["kept"] for s in out["slots"]), out
    assert any("kept" in n for n in out["notes"]), out


def test_matrix_without_a_declaration_names_what_is_missing(tmp_path, capsys):
    """No declared campaign: rc 1 and a sentence that names the fix, not a
    folder full of surprises."""
    f = Facebook(tmp_path, capsys, cfg_text())
    f.setup()
    r = f("campaign", "matrix", "--personas", "2", "--out",
           str(tmp_path / "matrix"), json=True)
    assert r.rc == 1, r
    assert "declares no campaign" in (r.out + r.err), r


def test_config_problems_names_a_bad_tier_and_a_bad_created(tmp_path):
    """The two new [campaign] keys are checked at load: a tier nobody
    speaks and a date the ladder cannot read are config problems, not
    surprises on the first round."""
    folder = tmp_path / "bad"
    folder.mkdir(parents=True)
    (folder / "config.toml").write_text(
        cfg_text(tables_extra='\n[campaign]\ntier = "general"\n'
                          'created = "last tuesday"\n'),
        encoding="utf-8")
    app = App(config=str(folder / "config.toml"), state=str(tmp_path / "st"))
    probs = app.cfg.problems()
    assert any("tier" in p for p in probs), probs
    assert any("created" in p for p in probs), probs