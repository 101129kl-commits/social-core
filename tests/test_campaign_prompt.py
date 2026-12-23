"""M7.2: the campaign block in the gen prompt, the per-angle saturation
budget, and the A/B variant assignment that keeps N deployments of one
campaign from sounding like a single template (ARMY-EVIDENCE F4).

The acceptance the plan pins: a fake gen work order's prompt carries the
phase and the saturation budget; two deployments of the same campaign get
different variant assignments; an angle that has used its budget stops
appearing in the prompt.
"""

import sqlite3
import time
from pathlib import Path

from conftest import Facebook, cfg_text, payload
from soc.core import campaign, persona
from soc.core.step import App


def _app(fb):
    """A cfg object for the module-level campaign calls, pointed at the
    harness deployment's own folder and state."""
    return App(config=str(fb.config), state=str(fb.state))


def _open_gen(fb):
    """Answer the first thread the writer may answer, but leave the gen
    order open so its payload (and prompt) can be read. `answer_first`
    also answers the gen order, which closes it; `tasks --kind gen` only
    lists open orders.

    The loop keeps going on `rc == 0` alone: the patrol shuffles the
    containers (a scheduler signature is a detection signal), so which
    thread lands on order #1 changes between runs — and a confirmed
    notable answers `manual` under the policy override, which is a clean
    `rc == 0` that opened no gen order. Waiting for the order that
    actually opened is the same rule `answer_thread` follows."""
    for tri in fb.triage_orders():
        r = fb.answer(tri["order_id"], verdict="ai_auto",
                      reason="a plain question")
        if r.rc != 0:
            continue
        if ((r.json or {}).get("data") or {}).get("gen_order"):
            return fb("tasks", "--kind", "gen", json=True).json["tasks"][0]
    raise AssertionError(f"no answerable thread: {fb.tasks()}")


def test_gen_prompt_carries_phase_and_budget(live_no_first_seen):
    fb = live_no_first_seen   # setup() done; strangers may auto-send
    assert fb("campaign", "new", "camp1").rc == 0, fb
    # declaring re-armed the dry run once; grant again like a person would
    assert fb("consent", "grant", "--note", "joined").rc == 0, fb
    gen = _open_gen(fb)
    assert gen["campaign"].startswith("## campaign"), gen
    prompt = gen["prompt"]
    assert gen["campaign"] in prompt, "the block must be inside the prompt"
    assert "目前階段：quiet" in prompt, prompt
    assert "各角度額度" in prompt, prompt
    assert "你的角度" in prompt, prompt
    assert "保證獲利" in prompt, "red-line words must reach the prompt"
    assert "命題" in prompt or "標的" in prompt, prompt


def test_undeclared_deployment_prompt_has_no_campaign(fb):
    assert fb("init").rc == 0, fb
    assert fb("persona", "use", "gentle_auntie").rc == 0, fb
    for url in ("https://www.facebook.com/groups/test",
                "https://www.facebook.com/testpage"):
        assert fb("scope", "add", url).rc == 0, fb
    assert fb("consent", "grant", "--note", "test").rc == 0, fb
    gen = _open_gen(fb)
    assert gen["campaign"] == "", gen
    assert "## campaign" not in gen["prompt"], gen["prompt"]


def test_two_deployments_get_different_variants(tmp_path, capsys):
    """The shared db is what tells two deployments apart: each takes an
    angle no other deployment on the campaign uses yet, so neither draft
    starts as the other's copy."""
    a = Facebook(tmp_path / "a", capsys, cfg_text())
    b = Facebook(tmp_path / "b", capsys, cfg_text())
    a.setup()
    b.setup()
    assert a("campaign", "new", "camp1").rc == 0, a
    # b joins the same campaign with its own copy of the definition: the
    # declaration that takes effect is per deployment, and a deployment
    # that only typed the id without the file would speak under nothing
    assert b("campaign", "new", "camp1").rc == 0, b
    app_a, app_b = _app(a), _app(b)
    va = campaign.assign_variant(app_a.cfg, "camp1")
    vb = campaign.assign_variant(app_b.cfg, "camp1")
    assert va["angle"] and vb["angle"], (va, vb)
    assert va["angle"] != vb["angle"], (va, vb)
    # idempotent: the same deployment keeps its angle, no reassignment
    again = campaign.assign_variant(app_a.cfg, "camp1")
    assert again["angle"] == va["angle"], again
    assert again["reassigned"] is False, again


def test_exhausted_angle_leaves_the_prompt(fb):
    """An angle that has used its budget stops shaping new drafts: the
    deployment moves to an angle that still has room, and the used-up angle
    no longer appears in the prompt's budget list (ARMY-EVIDENCE F4: the
    repetition curve is an inverted U, 2-3 exposures is the sweet spot)."""
    fb.setup()
    assert fb("campaign", "new", "camp1").rc == 0, fb
    app = _app(fb)
    first = campaign.assign_variant(app.cfg, "camp1")
    saturated = first["angle"]
    budget = campaign.angle_budget(app.cfg, "camp1")
    dep = campaign.ledger.deployment_key(app.cfg)
    # spend the whole budget of that angle, stamped at send time the way
    # record_sends stamps it
    db = sqlite3.connect(str(campaign.shared_path()))
    try:
        for i in range(budget):
            db.execute(
                "INSERT INTO post_refs(campaign, deployment, platform,"
                " identity, event_id, draft_id, phase, angle, ts)"
                " VALUES('camp1', ?, 'facebook', 'tester', ?, ?, '', ?, ?)",
                (dep, 100 + i, 100 + i, saturated, time.time()))
        db.commit()
    finally:
        db.close()
    text, data = campaign.for_prompt(app.cfg)
    assert data["reassigned"] is True, data
    assert data["angle"] != saturated, data
    assert data["usage"][saturated] == budget, data
    assert f"{saturated} {budget}/{budget}" not in text, text


def test_shared_variant_says_switch_wording(tmp_path, capsys):
    """When the bank runs out and a second deployment lands on the same
    angle, the prompt says the exact words the evidence asked for: other
    deployments use this variant too, so you must find another phrasing
    (independent sources persuade more than dependent ones)."""
    a = Facebook(tmp_path / "a", capsys, cfg_text())
    b = Facebook(tmp_path / "b", capsys, cfg_text())
    a.setup()
    b.setup()
    assert a("campaign", "new", "camp1").rc == 0, a
    assert b("campaign", "new", "camp1").rc == 0, b
    app_a, app_b = _app(a), _app(b)
    va = campaign.assign_variant(app_a.cfg, "camp1")
    vb = campaign.assign_variant(app_b.cfg, "camp1")
    assert va["angle"] != vb["angle"], (va, vb)
    # push b onto a's angle — what the assignment does when the bank is
    # smaller than the deployment count
    db = sqlite3.connect(str(campaign.shared_path()))
    try:
        db.execute("UPDATE variant_assignments SET angle=? WHERE campaign=?"
                   " AND deployment=?",
                   (va["angle"], "camp1",
                    campaign.ledger.deployment_key(app_b.cfg)))
        db.commit()
    finally:
        db.close()
    text, data = campaign.for_prompt(app_b.cfg)
    assert data["shared_with"], data
    assert "其他部署也用這個變體，你必須換一個說法" in text, text


BASE_PERSONA = {"name": "測試", "personality": "自然", "goal": "解答",
                "voice": {}, "stance_map": {}}


def test_persona_tier_and_campaign_fields():
    """Both M7.2 preset fields are optional and additive: a preset that
    declares them gets checked, one that does not validates as before."""
    assert persona.validate_persona(dict(BASE_PERSONA)) == []
    for tier in persona.TIERS:
        assert persona.validate_persona(dict(BASE_PERSONA, tier=tier)) == []
    bad = dict(BASE_PERSONA, tier="general")
    assert any("tier" in p for p in persona.validate_persona(bad)), bad
    assert persona.validate_persona(dict(BASE_PERSONA, campaign="camp1")) == []
    bad = dict(BASE_PERSONA, campaign=5)
    assert any("campaign" in p for p in persona.validate_persona(bad)), bad


def test_bundled_presets_still_validate():
    """The bundled presets declare no tier and no campaign, so they must
    load and validate exactly as before — M7.2 changed nothing about them."""
    seed = Path(persona.__file__).resolve().parent / "seed_data" / "presets"
    presets = sorted(seed.glob("*.toml"))
    assert len(presets) >= 9, presets
    for p in presets:
        problems = persona.validate_persona(persona.load_persona(p))
        assert problems == [], (p.name, problems)