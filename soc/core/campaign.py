"""The shared campaign layer: one narrative, N deployments, one state.

A deployment stays the only sender; this module adds the three facts and
the brake of docs/PLAN-army.md §2:

  * the campaign **definition** is a TOML file (`data/campaigns/<id>.toml`,
    the same layer as the persona presets): target, thesis, angle bank,
    phase script, red-line words, per-phase target volumes, screening
    thresholds, jurisdiction, trade-journal path;
  * the campaign **state** is the shared DB (`~/.soc/campaign.db`, or
    `$SOC_CAMPAIGN` — the same two-step rule as the ledger and the
    research queue): the current phase and its history, plus per-deployment
    post REFERENCES (deployment key + event id, never the post text);
  * attribution results (M7.5) will live in the same DB, computed from
    those references and discarded after computing.

The definition's `[volumes]` are declared goals; enforcement stays in each
deployment's own `[limits]` (law 5: one fact, one source). Phase moves are
typed by a human (`soc campaign phase <name>`) and ride in the consent
snapshot as state keys, so every deployment that declared the campaign
re-arms its dry run on its next round — the same path a persona or goal
change takes (PLAN-army §3).
"""

import os
import re
import sqlite3
import time
import tomllib
from pathlib import Path

from . import ledger

TIMEOUT_S = 30.0

# The phase script a campaign follows unless its own definition says
# otherwise (PLAN-army §2): quiet accumulation, rumor seeding, the boom
# itself, saturation, retreat, and distribution — selling into the noise
# the campaign made.
PHASES = ("quiet", "rumor", "boom", "saturation", "retreat", "distribution")

# Jurisdictions whose red-line word tables differ (M7.4 reads this; the
# definition declares which one applies — the same word may or may not be
# a red line depending on it, ARMY-EVIDENCE F6).
JURISDICTIONS = ("cn", "us", "kr", "jp", "tw")

SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns(
  id TEXT PRIMARY KEY,
  phase TEXT NOT NULL DEFAULT 'quiet',
  entered_at REAL NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS phase_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  campaign TEXT NOT NULL,
  phase TEXT NOT NULL,
  entered_at REAL NOT NULL,
  said_by TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_phase_history ON phase_history(campaign, id);
CREATE TABLE IF NOT EXISTS post_refs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  campaign TEXT NOT NULL,
  deployment TEXT NOT NULL,
  platform TEXT NOT NULL DEFAULT '',
  identity TEXT NOT NULL DEFAULT '',
  event_id INTEGER NOT NULL DEFAULT 0,
  draft_id INTEGER NOT NULL DEFAULT 0,
  phase TEXT NOT NULL DEFAULT '',
  ts REAL NOT NULL,
  UNIQUE(campaign, deployment, draft_id));
CREATE INDEX IF NOT EXISTS idx_post_refs ON post_refs(campaign, deployment);
"""

REQUIRED = ("ticker", "thesis")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class CampaignError(RuntimeError):
    """The shared state cannot be used, or a definition is broken."""


def shared_path():
    """Where the shared campaign state lives - above every deployment.

    Two steps, not three, exactly like the ledger and the research queue:
    `$SOC_CAMPAIGN` names the file outright, otherwise `~/.soc/campaign.db`.
    It never consults `[platform] id`, because the state is what lets N
    deployments share one narrative's phase.
    """
    env = os.environ.get("SOC_CAMPAIGN")
    if env:
        return Path(env).expanduser().resolve()
    return Path("~/.soc/campaign.db").expanduser().resolve()


def _open(write=True, path=None):
    """`(connection, path, problem)`; never raises, like `ledger.open_shared`."""
    p = Path(path) if path else shared_path()
    if not write and not p.exists():
        return None, str(p), ""
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(p), timeout=TIMEOUT_S, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=30000")
        db.executescript(SCHEMA)
        return db, str(p), ""
    except (sqlite3.Error, OSError) as e:
        return None, str(p), f"{type(e).__name__}: {e}"


# ------------------------------------------------------------------ definitions
def definition_dirs(cfg):
    """Where campaign definitions are looked for, in the order they win.

    The same layering as the persona presets: the repo's `data/campaigns`
    ships with the code and wins by name; a wheel install falls back to the
    packaged copy; a deployment's own `state/campaigns` fills the gaps, so
    a local definition is answerable without editing the repo. Never the
    cwd. Only the deployment folder is created on a read.
    """
    from .paths import packaged_seed

    out = [Path(cfg.paths.data) / "campaigns", packaged_seed("campaigns")]
    local = Path(cfg.paths.state) / "campaigns"
    local.mkdir(parents=True, exist_ok=True)
    out.append(local)
    return out


def template_path(cfg):
    """The shipped campaign template, repo-first, packaged fallback."""
    from .paths import packaged_seed

    p = Path(cfg.paths.data) / "campaigns" / "_template.toml"
    if p.exists():
        return p
    q = packaged_seed("campaigns") / "_template.toml"
    return q if q.exists() else p


def load_definition_file(path):
    with open(path, "rb") as f:
        return tomllib.load(f)


def definition_problems(d):
    """-> list of problems (empty = usable). Shape checks only; the values
    are the operator's."""
    bad = []
    for key in REQUIRED:
        if not str(d.get(key) or "").strip():
            bad.append(f"missing required key {key!r}")
    if "angles" in d and not isinstance(d.get("angles"), dict):
        bad.append("[angles] must be a table")
    script = d.get("script")
    if isinstance(script, dict) and "phases" in script:
        phases = script.get("phases")
        if not isinstance(phases, list) or not all(isinstance(p, str)
                                                  for p in phases):
            bad.append("[script] phases must be a list of strings")
        elif not phases:
            bad.append("[script] phases must not be empty")
    if "redlines" in d:
        red = d.get("redlines")
        if not isinstance(red, list) or not all(isinstance(r, str)
                                                for r in red):
            bad.append("redlines must be a list of strings")
    if "volumes" in d and not isinstance(d.get("volumes"), dict):
        bad.append("[volumes] must be a table")
    if "screen" in d and not isinstance(d.get("screen"), dict):
        bad.append("[screen] must be a table")
    juris = str(d.get("jurisdiction") or "")
    if juris and juris not in JURISDICTIONS:
        bad.append(f"jurisdiction {juris!r} is not one of "
                   f"{', '.join(JURISDICTIONS)}")
    if "journal_path" in d and not isinstance(d.get("journal_path"), str):
        bad.append("journal_path must be a string")
    return bad


def resolve_definition(cfg, cid):
    """`(path, dict, problems)` for one campaign id; path is "" when no
    file exists, problems lists what is broken about the one that does."""
    cid = str(cid or "").strip()
    if not cid:
        return "", {}, []
    for d in definition_dirs(cfg):
        p = Path(d) / f"{cid}.toml"
        if not p.exists():
            continue
        try:
            data = load_definition_file(p)
        except (OSError, tomllib.TOMLDecodeError) as e:
            return str(p), {}, [str(e)[:200]]
        return str(p), data, definition_problems(data)
    return "", {}, []


def list_definitions(cfg):
    """Every definition this machine can see, repo-first, unreadable ones
    kept with their problem so `show` can name them instead of hiding them."""
    seen, out = {}, []
    for d in definition_dirs(cfg):
        if not Path(d).exists():
            continue
        for p in sorted(Path(d).glob("*.toml")):
            if p.name.startswith("_") or p.stem in seen:
                continue
            seen[p.stem] = p
            row = {"id": p.stem, "path": str(p), "ticker": "", "thesis": "",
                   "problems": []}
            try:
                data = load_definition_file(p)
                row["problems"] = definition_problems(data)
                row["ticker"] = str(data.get("ticker") or "")
                row["thesis"] = str(data.get("thesis") or "")[:80]
            except (OSError, tomllib.TOMLDecodeError) as e:
                row["problems"] = [str(e)[:120]]
            out.append(row)
    return out


def check_id(text):
    """A campaign id is a file name: lowercase, no paths, no spaces."""
    cid = str(text or "").strip().lower()
    if not _ID_RE.match(cid):
        raise CampaignError(f"campaign id {text!r}: use lowercase letters, "
                            f"digits, '-' and '_', 1-64 characters")
    return cid


def declared_id(cfg):
    """The campaign this deployment speaks under, or "" when none."""
    return str((getattr(cfg, "campaign", None) or {}).get("id") or "").strip()


def phase_script(cfg, cid):
    """The phase order this campaign follows: its own definition when it
    declares one, else the canonical script."""
    _path, data, _problems = resolve_definition(cfg, cid)
    script = (data or {}).get("script")
    phases = script.get("phases") if isinstance(script, dict) else None
    if (isinstance(phases, list) and phases
            and all(isinstance(p, str) for p in phases)):
        return tuple(str(p) for p in phases)
    return PHASES


# ----------------------------------------------------------------------- state
def current_phase(cid, path=None):
    """The phase this campaign is in, or "" when it has not entered one."""
    cid = str(cid or "").strip()
    if not cid:
        return ""
    db, _, _ = _open(write=False, path=path)
    if db is None:
        return ""
    try:
        row = db.execute("SELECT phase FROM campaigns WHERE id=?",
                         (cid,)).fetchone()
        return str(row["phase"]) if row else ""
    finally:
        db.close()


def get_state(cid, path=None):
    """The state row for one campaign, or None when it never entered."""
    db, _, _ = _open(write=False, path=path)
    if db is None:
        return None
    try:
        row = db.execute("SELECT * FROM campaigns WHERE id=?",
                         (str(cid),)).fetchone()
        return dict(row) if row else None
    finally:
        db.close()


def history(cid, limit=20, path=None):
    """The phase declarations, newest first."""
    db, _, _ = _open(write=False, path=path)
    if db is None:
        return []
    try:
        rows = db.execute("SELECT * FROM phase_history WHERE campaign=?"
                          " ORDER BY id DESC LIMIT ?", (str(cid), int(limit)))
        return [dict(r) for r in rows.fetchall()]
    finally:
        db.close()


def set_phase(cfg, cid, phase, note="", now=None):
    """Enter a phase: the state row and the history row, in one transaction.

    Human-typed (the verb is the door). Raises CampaignError when the id is
    empty or the phase is not in this campaign's script. Re-declaring the
    phase it is already in only touches `updated_at` and appends the history
    row: `entered_at` keeps answering "since when has it been in force".
    """
    cid = str(cid or "").strip()
    if not cid:
        raise CampaignError("no campaign id: set [campaign] id or run "
                            "`soc campaign new <id>`")
    phase = str(phase or "").strip().lower()
    script = phase_script(cfg, cid)
    if phase not in script:
        raise CampaignError(f"{phase!r} is not a phase of campaign {cid!r} "
                            f"(script: {' -> '.join(script)})")
    now = float(now) if now is not None else time.time()
    db, path, problem = _open(write=True)
    if db is None:
        raise CampaignError(f"the shared campaign db is unavailable: {problem}")
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT phase FROM campaigns WHERE id=?",
                         (cid,)).fetchone()
        before = str(row["phase"]) if row else ""
        if before != phase:
            db.execute(
                "INSERT INTO campaigns(id, phase, entered_at, updated_at)"
                " VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET"
                " phase=excluded.phase, entered_at=excluded.entered_at,"
                " updated_at=excluded.updated_at", (cid, phase, now, now))
        else:
            db.execute("UPDATE campaigns SET updated_at=? WHERE id=?",
                       (now, cid))
        db.execute("INSERT INTO phase_history(campaign, phase, entered_at,"
                   " said_by, note) VALUES(?,?,?,?,?)",
                   (cid, phase, now, ledger.deployment_key(cfg),
                    str(note or "")[:200]))
        db.execute("COMMIT")
        return {"id": cid, "phase": phase, "before": before,
                "entered_at": now, "path": path}
    except sqlite3.Error as e:
        try:
            db.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise CampaignError(f"{type(e).__name__}: {e}")
    finally:
        db.close()


def record_sends(cfg, st, now=None):
    """Reference this deployment's sent posts in the shared campaign db.

    Law 5: the post's truth stays in the deployment's own database; this
    writes references only (deployment key + event id + draft id + the phase
    at record time), never the text. Idempotent — the unique key on
    (campaign, deployment, draft_id) means a round that runs twice records
    once, and a campaign declared late backfills the posts that already went
    out under it. A campaign db that cannot be opened is a line in the
    returned dict, never a failed round.
    """
    cid = declared_id(cfg)
    out = {"campaign": cid}
    if not cid:
        return out
    rows = st.drafts(status="sent", limit=1000)
    if not rows:
        out["recorded"] = 0
        return out
    db, path, problem = _open(write=True)
    if db is None:
        out["problem"] = f"campaign db unavailable: {problem}"
        return out
    try:
        phase = current_phase(cid)
        dep = ledger.deployment_key(cfg)
        now = float(now) if now is not None else time.time()
        n = 0
        for d in rows:
            cur = db.execute(
                "INSERT OR IGNORE INTO post_refs(campaign, deployment,"
                " platform, identity, event_id, draft_id, phase, ts)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (cid, dep, str(cfg.platform or ""), str(cfg.identity or ""),
                 int(d.get("event_id") or 0), int(d.get("id") or 0), phase,
                 float(d.get("updated_at") or now)))
            n += int(cur.rowcount or 0)
        out.update({"recorded": n, "path": path})
        return out
    finally:
        db.close()


def status(path=None):
    """Machine-wide campaign state: every campaign's phase, and each
    deployment's last post time and reference count. Read-only, like
    `status-all`: no second state, no cross-table joins."""
    db, where, problem = _open(write=False, path=path)
    out = {"path": where, "campaigns": [], "problem": problem}
    if db is None:
        return out
    try:
        rows = db.execute("SELECT * FROM campaigns ORDER BY id").fetchall()
        for c in rows:
            cid = str(c["id"])
            deps = db.execute(
                "SELECT deployment, platform, identity, COUNT(*) AS refs,"
                " MAX(ts) AS last_post_at FROM post_refs WHERE campaign=?"
                " GROUP BY deployment ORDER BY deployment",
                (cid,)).fetchall()
            hist = db.execute(
                "SELECT phase, entered_at, said_by, note FROM phase_history"
                " WHERE campaign=? ORDER BY id DESC LIMIT 10",
                (cid,)).fetchall()
            out["campaigns"].append({
                "id": cid, "phase": str(c["phase"] or ""),
                "entered_at": float(c["entered_at"] or 0),
                "updated_at": float(c["updated_at"] or 0),
                "refs": int(sum(int(d["refs"]) for d in deps)),
                "deployments": [dict(d) for d in deps],
                "history": [dict(h) for h in hist],
            })
    except sqlite3.Error as e:
        out["problem"] = f"{type(e).__name__}: {e}"
    finally:
        db.close()
    return out


def doctor_row(cfg, st, now=None):
    """One `doctor` row: off is honest, a missing or broken definition is
    red, an unentered campaign is a warning (same four states as briefing)."""
    from .util import human_ts

    cid = declared_id(cfg)
    if not cid:
        return {"name": "campaign", "ok": True,
                "detail": "off — this deployment declares no [campaign] id "
                          "(join one with `soc campaign new <id>`)",
                "problems": [], "warnings": [],
                "notes": ["a declared campaign puts this deployment's sent "
                          "posts into the shared campaign db as references "
                          "only, and a phase move re-arms its dry run like a "
                          "persona change"]}
    path, data, problems = resolve_definition(cfg, cid)
    if not path:
        return {"name": "campaign", "ok": False,
                "detail": f"[campaign] id = {cid!r} but no definition file",
                "problems": [f"[campaign] id = {cid!r}: no {cid}.toml in "
                             f"data/campaigns or state/campaigns — create one "
                             f"with `soc campaign new {cid}`"],
                "warnings": [], "notes": []}
    if problems:
        return {"name": "campaign", "ok": False,
                "detail": f"definition {cid} at {path} is broken",
                "problems": [f"campaign definition {cid}: {p}"
                             for p in problems],
                "warnings": [], "notes": []}
    db, _where, p2 = _open(write=False)
    phase, refs, deps = "", 0, 0
    if db is None:
        p2 = p2 or ""
    else:
        try:
            row = db.execute("SELECT phase FROM campaigns WHERE id=?",
                             (cid,)).fetchone()
            phase = str(row["phase"]) if row else ""
            agg = db.execute(
                "SELECT COUNT(*) AS n, COUNT(DISTINCT deployment) AS d"
                " FROM post_refs WHERE campaign=?", (cid,)).fetchone()
            refs, deps = int(agg["n"] or 0), int(agg["d"] or 0)
        except sqlite3.Error as e:
            p2 = f"{type(e).__name__}: {e}"
        finally:
            db.close()
    warns = []
    notes = []
    if not phase:
        warns.append(f"campaign {cid!r} is declared but has not entered a "
                     f"phase: `soc campaign phase <name>` to start "
                     f"(script: {' -> '.join(phase_script(cfg, cid))})")
    jp = str(data.get("journal_path") or "")
    if jp:
        jpath = Path(jp)
        if not jpath.is_absolute():
            jpath = Path(cfg.paths.repo) / jp
        if not jpath.exists():
            warns.append(f"trade journal {jp} does not exist yet — the "
                         f"screener and the attribution have no price/volume "
                         f"data to read")
    state = get_state(cid) or {}
    detail = (f"{cid} — {data.get('ticker') or '?'}: "
              f"{str(data.get('thesis') or '').strip()[:60]}")
    if phase and state.get("entered_at"):
        detail += (f"; phase {phase} since "
                   f"{human_ts(float(state['entered_at']), cfg.tz)[:16]}")
    elif phase:
        detail += f"; phase {phase}"
    if refs:
        detail += f"; {refs} reference(s) from {deps} deployment(s)"
    if p2:
        notes.append(f"shared state unreadable: {p2}")
    return {"name": "campaign", "ok": True, "detail": detail,
            "problems": [], "warnings": warns, "notes": notes}