"""The shared campaign layer: one narrative, N deployments, one state.

A deployment stays the only sender; this module adds the three facts and
the brake of docs/PLAN-army.md §2:

  * the campaign **definition** is a TOML file (`data/campaigns/<id>.toml`,
    the same layer as the persona presets): target, thesis, angle bank,
    phase script, red-line words, per-phase target volumes, per-angle
    saturation budget, screening thresholds, jurisdiction, trade-journal
    path;
  * the campaign **state** is the shared DB (`~/.soc/campaign.db`, or
    `$SOC_CAMPAIGN` — the same two-step rule as the ledger and the
    research queue): the current phase and its history, per-deployment
    post REFERENCES (deployment key + event id, never the post text),
    and the A/B variant assignment that gives each deployment its own
    angle (M7.2);
  * the attribution table (M7.5) is computed from those references, the
    declared journal's price history, and each deployment's sentiment
    samples, then thrown away — no second store, no model.

The gate's two campaign atoms (M7.4) read these facts through
`gate_context()` — one resolution per evaluation, so an atom never opens
a file of its own: the red-line words (the definition's own plus the
jurisdiction's statutory baseline) and the trade journal's reverse trades
inside the same-day/next-day window (ARMY-EVIDENCE F6/C13).

The definition's `[volumes]` are declared goals; enforcement stays in each
deployment's own `[limits]` (law 5: one fact, one source). Phase moves are
typed by a human (`soc campaign phase <name>`) and ride in the consent
snapshot as state keys, so every deployment that declared the campaign
re-arms its dry run on its next round — the same path a persona or goal
change takes (PLAN-army §3).
"""

import json
import os
import re
import sqlite3
import time
import tomllib
from datetime import datetime, timedelta
from pathlib import Path

from . import ledger, util
from .shared.humanizer import dedup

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
  angle TEXT NOT NULL DEFAULT '',
  ts REAL NOT NULL,
  UNIQUE(campaign, deployment, draft_id));
CREATE INDEX IF NOT EXISTS idx_post_refs ON post_refs(campaign, deployment);
CREATE TABLE IF NOT EXISTS variant_assignments(
  campaign TEXT NOT NULL,
  deployment TEXT NOT NULL,
  angle TEXT NOT NULL DEFAULT '',
  variant INTEGER NOT NULL DEFAULT 0,
  assigned_at REAL NOT NULL DEFAULT 0,
  UNIQUE(campaign, deployment));
CREATE INDEX IF NOT EXISTS idx_variant_assignments
  ON variant_assignments(campaign, angle);
"""

REQUIRED = ("ticker", "thesis")

# The [screen] thresholds with their defaults (M7.0). Every one is a gate:
# a row outside any band is excluded with the reason spelled out. Two of
# them also shape the scores — see screen_candidates. 0 means "no ceiling"
# for the two maxima; max_baseline = 0 instead means "use the highest
# baseline observed in this snapshot" (the ranking is what matters, not an
# absolute number).
SCREEN_DEFAULTS = {"min_float": 0.05, "max_float": 0.30,
                   "min_turnover": 50_000_000.0, "max_turnover": 0.0,
                   "min_price": 5.0, "max_price": 300.0,
                   "min_baseline": 20.0, "max_baseline": 0.0}

# the per-row numbers the journal must carry (a row missing one is skipped
# with the field named, never guessed)
SCREEN_ROW_FIELDS = ("price", "float_ratio", "avg_turnover",
                     "baseline_posts_day")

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
        _migrate(db)
        return db, str(p), ""
    except (sqlite3.Error, OSError) as e:
        return None, str(p), f"{type(e).__name__}: {e}"


def _migrate(db):
    """Additive-only column growth for databases created before M7.2 (law
    4): `CREATE TABLE IF NOT EXISTS` never touches an existing table, so a
    pre-M7.2 `post_refs` would silently lack the `angle` column. Add it when
    missing; never alter or drop what is already there. M7.5 grows `variant`
    the same way: -1 means "not stamped", and a reader falls back to the
    deployment's current assignment."""
    cols = {r["name"] for r in db.execute("PRAGMA table_info(post_refs)")}
    if cols and "angle" not in cols:
        db.execute("ALTER TABLE post_refs ADD COLUMN angle TEXT NOT NULL"
                   " DEFAULT ''")
    if cols and "variant" not in cols:
        db.execute("ALTER TABLE post_refs ADD COLUMN variant INTEGER NOT NULL"
                   " DEFAULT -1")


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
    elif isinstance(d.get("screen"), dict):
        for key in SCREEN_DEFAULTS:
            val = d["screen"].get(key)
            if key in d["screen"] and (isinstance(val, bool)
                                       or not isinstance(val, (int, float))):
                bad.append(f"[screen] {key} must be a number")
    if "budget" in d and not isinstance(d.get("budget"), dict):
        bad.append("[budget] must be a table")
    elif isinstance(d.get("budget"), dict):
        val = d["budget"].get("per_angle")
        if "per_angle" in d["budget"] and (isinstance(val, bool)
                                           or not isinstance(val, int)
                                           or val <= 0):
            bad.append("[budget] per_angle must be a positive whole number")
    if "penetration" in d and not isinstance(d.get("penetration"), dict):
        bad.append("[penetration] must be a table")
    elif isinstance(d.get("penetration"), dict):
        for key in ("baseline", "critical"):
            val = d["penetration"].get(key)
            if key in d["penetration"] and (isinstance(val, bool)
                                            or not isinstance(val, (int, float))):
                bad.append(f"[penetration] {key} must be a number")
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


def journal_path(cfg, data):
    """Where the price/volume journal of one definition lives. Relative
    paths are repo-relative (the journal ships with the repo, like data/);
    absolute paths are used as-is. "" when the definition declares none."""
    jp = str((data or {}).get("journal_path") or "").strip()
    if not jp:
        return Path("")
    p = Path(jp)
    return p if p.is_absolute() else Path(cfg.paths.repo) / jp


# --------------------------------------------------- M7.4: red lines, trades
# The jurisdiction's statutory baseline (ARMY-EVIDENCE F6/C13): the same word
# may or may not be a red line depending on the jurisdiction, so the table
# follows the jurisdiction and is never one universal list. Each table is a
# conservative baseline of statutory language and the touting claims the
# regulators named in the evidence; a definition's own `redlines` are always
# additive on top of it, and the tables are revisable as evidence grows —
# they are not legal advice.
JURISDICTION_REDLINE_BASELINES = {
    # 證券法 55 條（操縱／搶帽子）、78 條（虛假資訊）
    "cn": ("保證獲利", "穩賺不賠", "明牌", "內幕消息", "必漲"),
    # 10b-5＋touting 披露（SEC 2022 名人貼文案：未披露的賣出計劃）
    "us": ("guaranteed profit", "guaranteed returns", "risk-free",
           "insider information", "sure bet"),
    # 資本市場法 176 條（시세조종）、178 條（부정거래）
    "kr": ("수익 보장", "무조건 상승", "내막 정보", "확실한 수익"),
    # 金商法 158 條（風説流布／偽計）、159 條
    "jp": ("確定利得", "無条件上昇", "内部情報", "儲かる保証"),
    # 證交法 155 條（操縱）
    "tw": ("保證獲利", "穩賺不賠", "內線消息"),
}

# The campaign's narrative is long — it pumps — so the reverse trade in the
# journal is a sell. A short campaign would declare its own direction as an
# additive field; the atom never guesses it (PLAN-army §4 M7.4).
REVERSE_SIDE = "sell"

# The trade journal rows carry trades as an optional list of
# {"side": "buy"|"sell", "date": "YYYY-MM-DD"} entries (the template
# documents the shape). A row without `trades` is a row with no trade record:
# the atom is silent on it, the same way a row missing a required field is
# skipped and never guessed.
TRADE_SIDES = ("buy", "sell")


def redline_words(data):
    """The red-line words a draft is checked against, in one order: the
    definition's own `redlines` first (the operator's words, declaration
    order), then the jurisdiction's statutory baseline for the words the
    definition does not already carry. An undeclared jurisdiction adds no
    baseline — silence is not somebody else's fact (M7.4)."""
    d = data or {}
    out = []
    for w in d.get("redlines") or []:
        w = str(w).strip()
        if w and w not in out:
            out.append(w)
    juris = str(d.get("jurisdiction") or "").strip().lower()
    for w in JURISDICTION_REDLINE_BASELINES.get(juris, ()):
        if w not in out:
            out.append(w)
    return out


def _day_window(now=None, tz=""):
    """(today, yesterday) as "YYYY-MM-DD" strings in the deployment's zone.
    The window is the 金永榮案 standard: a post and a reverse trade on the
    same day or the next day are closely linked, and a disclaimer does not
    break it (ARMY-EVIDENCE F6). A bad [tz] must not kill a round, so this
    rides on `util.day_str`'s fallback."""
    today = util.day_str(now, tz)
    try:
        d = datetime.strptime(today, "%Y-%m-%d")
    except ValueError:
        return today, ""
    return today, (d - timedelta(days=1)).strftime("%Y-%m-%d")


def _scan_trades(rows, ticker, today, yesterday, out):
    """The reverse trades of the campaign ticker inside the window, or None.
    A malformed trade entry on a matching row is a named problem on `out`
    (the screener's rule: skipped and named, never guessed), and it marks
    the check as unable to run — a bad entry is not a silent pass."""
    hit = None
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        if str(r.get("ticker") or "").strip() != ticker:
            continue
        trades = r.get("trades")
        if trades is None:
            continue
        if not isinstance(trades, list):
            out["unavailable"].append(
                f"journal row {ticker!r}: 'trades' must be a list, got "
                f"{type(trades).__name__}")
            out["near_trade_checked"] = False
            continue
        for entry in trades:
            if not isinstance(entry, dict):
                out["unavailable"].append(
                    f"journal row {ticker!r}: trade entry must be a table, "
                    f"got {type(entry).__name__}")
                out["near_trade_checked"] = False
                continue
            side = str(entry.get("side") or "").strip().lower()
            date = str(entry.get("date") or "").strip()
            if side not in TRADE_SIDES:
                out["unavailable"].append(
                    f"journal row {ticker!r}: trade side {entry.get('side')!r} "
                    f"is not one of {', '.join(TRADE_SIDES)}")
                out["near_trade_checked"] = False
                continue
            try:
                datetime.strptime(date, "%Y-%m-%d")
            except ValueError:
                out["unavailable"].append(
                    f"journal row {ticker!r}: trade date {entry.get('date')!r} "
                    f"is not a YYYY-MM-DD calendar date")
                out["near_trade_checked"] = False
                continue
            if side == REVERSE_SIDE and date in (today, yesterday) and not hit:
                hit = {"ticker": ticker, "side": side, "date": date}
    return hit


def gate_context(cfg, draft_text, now=None):
    """The campaign facts the gate's two core atoms read, resolved once per
    evaluation (`gate.build_ctx` calls this). Never raises: every fact is
    either an answer or a named problem in `unavailable`, which the gate
    surfaces as "check could not run" — an unavailable check is the most
    dangerous kind of green, so it is never read as a pass.

    The two atoms are silent when no `[campaign]` is declared (the pack
    contract's old rule: silence is not somebody else's fact), and each is
    silent when its own input is not declared: no `journal_path` means no
    trade record to check, and an undeclared jurisdiction adds no baseline.
    A declared-but-missing journal is silent too — nothing has been fed yet,
    and `doctor` already warns about the file — while a declared journal
    that exists but cannot be parsed is a named problem.
    """
    cid = declared_id(cfg)
    out = {"id": cid, "active": bool(cid), "ticker": "", "jurisdiction": "",
           "redlines": [], "redline_hits": [], "redline_checked": False,
           "near_trade": None, "near_trade_checked": False,
           "unavailable": []}
    if not cid:
        return out
    path, data, problems = resolve_definition(cfg, cid)
    out["ticker"] = str(data.get("ticker") or "").strip()
    out["jurisdiction"] = str(data.get("jurisdiction") or "").strip().lower()
    out["redlines"] = redline_words(data)
    if not path:
        out["unavailable"].append(
            f"campaign {cid!r}: no definition file ({cid}.toml in "
            f"data/campaigns or state/campaigns)")
        return out
    if problems and not data:
        # the file is there but unreadable: name it, do not read it as clean
        out["unavailable"].append(
            f"campaign {cid!r} definition {path}: " + "; ".join(problems))
        return out
    # shape problems do not stop the check: the values are the operator's
    out["redline_checked"] = True
    hay = str(draft_text or "").lower()
    out["redline_hits"] = sorted({w for w in out["redlines"]
                                  if w and w.lower() in hay})
    ticker = out["ticker"]
    if not str(data.get("journal_path") or "").strip():
        # no journal declared at all: no trade record exists to check
        # against. (`journal_path` answers Path("") for this case, and
        # str(Path("")) is "." — the raw declaration is the honest test.)
        out["near_trade_checked"] = True
        return out
    jpath = journal_path(cfg, data)
    if not Path(jpath).exists():
        # declared but not fed yet: same silence, the file simply is not
        # there; `doctor` already names a missing journal
        out["near_trade_checked"] = True
        return out
    rows, problem = load_journal(jpath)
    if problem:
        out["unavailable"].append(f"trade journal {jpath}: {problem}")
        return out
    if not ticker:
        out["unavailable"].append(
            f"campaign {cid!r}: the definition declares no ticker, so journal "
            f"rows cannot be matched")
        return out
    today, yesterday = _day_window(now, cfg.tz)
    out["near_trade"] = _scan_trades(rows, ticker, today, yesterday, out)
    out["near_trade_checked"] = True
    return out


def near_trade_reason(hit):
    """The human-readable half of the `campaign.near_trade:` hold reason:
    what the journal showed, and the standard it is held under."""
    return (f"標的 {hit['ticker']} 的交易日誌顯示 {hit['date']} 反向賣出——"
            f"發帖與反向交易同日或次日相鄰（金永榮案認定標準："
            f"緊密關聯即構成操縱，免責聲明不阻卻）")


# ------------------------------------------------------------------ screen
def screen_thresholds(cfg, cid):
    """The [screen] table of one definition with defaults filled in.
    Non-numeric values fall back to the default (definition_problems is
    what names them; this function only needs numbers)."""
    _path, data, _problems = resolve_definition(cfg, cid)
    raw = (data or {}).get("screen")
    out = dict(SCREEN_DEFAULTS)
    if isinstance(raw, dict):
        for key in SCREEN_DEFAULTS:
            val = raw.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                out[key] = float(val)
    return out


def load_journal(path):
    """`(rows, problem)` — the declared snapshot file. A JSON array of row
    tables, or an object with a `rows` key; never raises, like everything
    else that touches a file."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        return [], f"cannot read {path}: {e}"
    except json.JSONDecodeError as e:
        return [], f"{path} is not valid JSON: {e}"
    if isinstance(raw, dict):
        raw = raw.get("rows")
    if not isinstance(raw, list):
        return [], (f"{path}: expected a JSON array of row tables "
                    f"(or an object with a 'rows' key)")
    return raw, ""


def screen_candidates(cfg, cid):
    """M7.0: the deterministic screener over the declared journal.

    No model, only thresholds and ranking (PLAN-army §4 M7.0): every row
    is gated on all four bands — float ratio, turnover, price, baseline
    discussion — and the survivors get two scores in [0, 1]:

      * `easy_move` — how scarce the float is inside its band. Low float
        pumps harder (CEPR/Hamrick 2018: 4-6x, ARMY-EVIDENCE F2).
      * `quiet` — how low the daily discussion baseline is against the
        ceiling (the declared `max_baseline`, or the highest baseline
        observed in this snapshot when it is 0). The Korea SG case picked
        low-attention names to stay out of the regulator's sight (F2).

    `leverage` is the product: a name has to be both easy to move and
    unremarkable, which is exactly what the evidence says was picked.
    Rows that fail a gate are kept with the reason named, so a human sees
    what the screen threw away and why."""
    th = screen_thresholds(cfg, cid)
    _path, data, problems = resolve_definition(cfg, cid)
    path = journal_path(cfg, data)
    out = {"campaign": cid, "journal": str(path), "thresholds": th,
           "definition_problems": problems,
           "candidates": [], "skipped": [], "problem": ""}
    if not str(path):
        out["problem"] = ("the campaign definition declares no journal_path "
                          "(set one in the definition's top-level keys)")
        return out
    if not Path(path).exists():
        out["problem"] = (f"trade journal {path} does not exist — feed it "
                          f"price/volume snapshots (the definition's "
                          f"journal_path points here)")
        return out
    rows, problem = load_journal(path)
    if problem:
        out["problem"] = problem
        return out
    # the quiet ceiling: a declared max_baseline is respected as-is (even
    # when it sits at or below the floor, which collapses the band and
    # scores everyone 1.0); only an undeclared (<= 0) ceiling falls back to
    # the snapshot's own highest baseline, because ranking is the point and
    # not an absolute number
    ceiling = th["max_baseline"]
    if ceiling <= 0:
        observed = [float(r.get("baseline_posts_day"))
                    for r in rows if isinstance(r, dict)
                    and isinstance(r.get("baseline_posts_day"), (int, float))
                    and not isinstance(r.get("baseline_posts_day"), bool)]
        ceiling = max(observed) if observed else th["min_baseline"]
    float_band = th["max_float"] - th["min_float"]
    quiet_band = ceiling - th["min_baseline"]
    for r in rows:
        if not isinstance(r, dict):
            out["skipped"].append({"ticker": "", "why": "row is not a table"})
            continue
        ticker = str(r.get("ticker") or "").strip()
        if not ticker:
            out["skipped"].append({"ticker": "?", "why": "no ticker"})
            continue
        nums, bad = {}, ""
        for key in SCREEN_ROW_FIELDS:
            val = r.get(key)
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                bad = f"{key} missing or not a number"
                break
            nums[key] = float(val)
        if bad:
            out["skipped"].append({"ticker": ticker, "why": bad})
            continue
        gates = []
        if not (th["min_float"] <= nums["float_ratio"] <= th["max_float"]):
            gates.append(f"float {nums['float_ratio']:.3f} outside "
                         f"[{th['min_float']:.3f}, {th['max_float']:.3f}]")
        if nums["avg_turnover"] < th["min_turnover"]:
            gates.append(f"turnover {nums['avg_turnover']:.0f} below floor "
                         f"{th['min_turnover']:.0f}")
        elif th["max_turnover"] > 0 and \
                nums["avg_turnover"] > th["max_turnover"]:
            gates.append(f"turnover {nums['avg_turnover']:.0f} above ceiling "
                         f"{th['max_turnover']:.0f}")
        if not (th["min_price"] <= nums["price"] <= th["max_price"]):
            gates.append(f"price {nums['price']:.2f} outside "
                         f"[{th['min_price']:.2f}, {th['max_price']:.2f}]")
        if nums["baseline_posts_day"] < th["min_baseline"]:
            gates.append(f"baseline {nums['baseline_posts_day']:.0f} below "
                         f"floor {th['min_baseline']:.0f} (no audience)")
        elif ceiling > th["min_baseline"] and \
                nums["baseline_posts_day"] > ceiling:
            gates.append(f"baseline {nums['baseline_posts_day']:.0f} above "
                         f"ceiling {ceiling:.0f} (too much heat)")
        if gates:
            out["skipped"].append({"ticker": ticker, "why": "; ".join(gates)})
            continue
        easy = ((th["max_float"] - nums["float_ratio"]) / float_band
                if float_band > 0 else 1.0)
        quiet = ((ceiling - nums["baseline_posts_day"]) / quiet_band
                 if quiet_band > 0 else 1.0)
        out["candidates"].append({
            "ticker": ticker, "name": str(r.get("name") or ""),
            "price": nums["price"], "float_ratio": nums["float_ratio"],
            "avg_turnover": nums["avg_turnover"],
            "baseline_posts_day": nums["baseline_posts_day"],
            "easy_move": round(easy, 3), "quiet": round(quiet, 3),
            "leverage": round(easy * quiet, 3)})
    out["candidates"].sort(key=lambda c: (-c["leverage"], c["ticker"]))
    if not out["candidates"] and not out["skipped"]:
        out["problem"] = f"{path} has no rows"
    return out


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
    writes references only (deployment key + event id + draft id + the phase,
    the angle, and the A/B variant at record time), never the text. The angle
    and the variant are stamped here so a later reassignment does not move
    this post's history (M7.2; the variant follows the same rule from M7.5,
    and -1 means this deployment had no assignment when it posted).
    Idempotent — the unique key on (campaign, deployment, draft_id) means a
    round that runs twice records once, and a campaign declared late
    backfills the posts that already went out under it. A campaign db that
    cannot be opened is a line in the returned dict, never a failed round.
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
        row = db.execute("SELECT angle, variant FROM variant_assignments"
                         " WHERE campaign=? AND deployment=?",
                         (cid, dep)).fetchone()
        angle = str(row["angle"]) if row is not None else ""
        variant = int(row["variant"]) if row is not None else -1
        n = 0
        for d in rows:
            cur = db.execute(
                "INSERT OR IGNORE INTO post_refs(campaign, deployment,"
                " platform, identity, event_id, draft_id, phase, angle,"
                " variant, ts) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (cid, dep, str(cfg.platform or ""), str(cfg.identity or ""),
                 int(d.get("event_id") or 0), int(d.get("id") or 0), phase,
                 angle, variant, float(d.get("updated_at") or now)))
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


def _as_float(val, default):
    """A definition number, or the default when it is missing or not one
    (same rule `screen_thresholds` uses for the `[screen]` table)."""
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return default


# Tipping mass for penetration (M7.3, ARMY-EVIDENCE F3): the committed-
# minority experiments put it at 15-25%, and a negative contamination tips
# lower (about 20%) than a positive one (about 40%). The definition declares
# which threshold applies; this is the fallback when it declares none.
PENETRATION_DEFAULT_CRITICAL = 0.20


def wind_curves(cfg):
    """Per-container sentiment wind curves across this machine's deployments.

    Read-only polling, the same shape as `status-all`: discover the
    deployments from the shared ledger, open each one's own database
    (mode=ro), read its sentiment samples, and aggregate them here in
    Python. No cross-database join and no second store — each deployment's
    samples stay in the database that wrote them. Containers are grouped by
    key, so the same place scoped by two deployments reads as one curve. A
    database that is not here, or that predates the sentiment table,
    contributes nothing and is named in `problems`, never silently counted
    as zero."""
    out = {"containers": [], "deployments": [], "problems": []}
    cross = ledger.cross_status(cfg)
    per_container = {}
    for dep in cross.get("deployments", []):
        key = str(dep.get("deployment") or "")
        dbp = dep.get("db_path") or ""
        if not dbp or not Path(dbp).exists():
            out["problems"].append(f"{key}: its database is not here, so its"
                                   " samples are unknown, not zero")
            continue
        try:
            con = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True,
                                  timeout=TIMEOUT_S)
            con.row_factory = sqlite3.Row
        except sqlite3.Error as e:
            out["problems"].append(f"{key}: cannot open its database ({e})")
            continue
        try:
            # Two reads, no join: the container id -> key map, then the
            # samples. A database that predates M7.3 has no table yet, and
            # that is an empty contribution, not an error.
            id2key = {int(r["id"]): str(r["key"]) for r in con.execute(
                "SELECT id, key FROM containers")}
            try:
                samples = con.execute(
                    "SELECT container_id, score, ts FROM sentiment_samples"
                    " ORDER BY ts").fetchall()
            except sqlite3.Error:
                samples = []
            n = 0
            for r in samples:
                n += 1
                ck = id2key.get(int(r["container_id"] or 0), "")
                b = per_container.get(ck)
                if b is None:
                    b = {"container": ck, "n": 0, "sum": 0.0, "min": None,
                         "max": None, "first_ts": None, "last_ts": None}
                    per_container[ck] = b
                score = float(r["score"] or 0.0)
                ts = float(r["ts"] or 0.0)
                b["n"] += 1
                b["sum"] += score
                if b["min"] is None or score < b["min"]:
                    b["min"] = score
                if b["max"] is None or score > b["max"]:
                    b["max"] = score
                if b["first_ts"] is None or ts < b["first_ts"]:
                    b["first_ts"] = ts
                if b["last_ts"] is None or ts > b["last_ts"]:
                    b["last_ts"] = ts
            out["deployments"].append({"deployment": key, "samples": n})
        finally:
            con.close()
    for b in per_container.values():
        b["mean"] = round(b["sum"] / b["n"], 3) if b["n"] else 0.0
        del b["sum"]
    out["containers"] = sorted(per_container.values(), key=lambda b: -b["n"])
    return out


def penetration(cfg, cid, path=None):
    """Campaign posts as a share of the target's baseline discussion (M7.3,
    ARMY-EVIDENCE F3). The committed-minority experiments put tipping mass at
    15-25% penetration, so the ratio is reported beside the absolute post
    count and checked against the threshold the definition declares. Pure
    arithmetic on the shared DB's references and the definition's numbers —
    no model, no second store."""
    _path, data, problems = resolve_definition(cfg, cid)
    data = data if isinstance(data, dict) else {}
    raw = data.get("penetration")
    raw = raw if isinstance(raw, dict) else {}
    baseline = _as_float(raw.get("baseline"), 0.0)
    critical = _as_float(raw.get("critical"), PENETRATION_DEFAULT_CRITICAL)
    db, where, problem = _open(write=False, path=path)
    posts = 0
    if db is not None:
        try:
            row = db.execute("SELECT COUNT(*) AS n FROM post_refs"
                             " WHERE campaign=?", (str(cid),)).fetchone()
            posts = int(row["n"] or 0)
        except sqlite3.Error as e:
            problem = problem or f"{type(e).__name__}: {e}"
        finally:
            db.close()
    ratio = (posts / baseline) if baseline > 0 else 0.0
    return {"campaign": str(cid), "posts": posts, "baseline": baseline,
            "ratio": round(ratio, 4), "critical": critical,
            "tipping": bool(baseline > 0 and ratio >= critical),
            "problem": problem, "problems": problems}


# ------------------------------------------------------- narrative + budget
# M7.2: the campaign block the gen prompt carries, the per-angle saturation
# budget, and the A/B variant assignment that keeps N deployments from
# sounding like one template (ARMY-EVIDENCE F4: the repetition curve is an
# inverted U — 2-3 exposures is the sweet spot, 7+ backfires; independent
# sources persuade more than dependent ones).

# Sweet-spot exposure per angle when the definition declares no [budget].
ANGLE_BUDGET_DEFAULT = 3


def angle_bank(cfg, cid):
    """The definition's [angles] table as an ordered list of (key, text).
    Declaration order wins, so the bank reads the same way in every
    deployment's prompt."""
    _path, data, _problems = resolve_definition(cfg, cid)
    raw = (data or {}).get("angles")
    if not isinstance(raw, dict):
        return []
    return [(str(k), str(v)) for k, v in raw.items()]


def angle_budget(cfg, cid):
    """How many exposures one angle gets before it is saturated. Read from
    the definition's [budget] per_angle; the default is the sweet spot."""
    _path, data, _problems = resolve_definition(cfg, cid)
    raw = (data or {}).get("budget")
    if isinstance(raw, dict):
        val = raw.get("per_angle")
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return int(val)
    return ANGLE_BUDGET_DEFAULT


def _usage_of(db, cid):
    """{angle: sent-post count} read on an open connection. The angle a post
    was recorded under wins (stamped at send time, M7.2); a reference that
    predates the angle column falls back to the deployment's current
    assignment. One source (this db), no cross-deployment reads."""
    rows = db.execute(
        "SELECT COALESCE(NULLIF(p.angle, ''), v.angle, '') AS angle,"
        " COUNT(p.id) AS n"
        " FROM post_refs p"
        " LEFT JOIN variant_assignments v ON v.campaign = p.campaign"
        "   AND v.deployment = p.deployment"
        " WHERE p.campaign = ? GROUP BY 1", (str(cid),)).fetchall()
    return {str(r["angle"]): int(r["n"] or 0) for r in rows}


def angle_usage(cid, path=None):
    """{angle: sent-post count} for one campaign. Read-only, like
    `status`: no second state, no cross-deployment reads."""
    db, _, _ = _open(write=False, path=path)
    if db is None:
        return {}
    try:
        return _usage_of(db, cid)
    except sqlite3.Error:
        return {}
    finally:
        db.close()


def assign_variant(cfg, cid):
    """Give this deployment its angle (and A/B variant) in the campaign.

    Idempotent: a deployment that already has an assignment keeps it,
    unless its angle has used up its budget and another angle still has
    room — then it moves, because a saturated angle must stop shaping new
    drafts. A fresh assignment takes an angle no other deployment on this
    campaign uses yet (declaration order), so two deployments of the same
    campaign get different angles while the bank has room; the variant
    index counts how many deployments already speak under that angle,
    which is what the prompt's lexical-diversity line reports. Raises
    CampaignError only when the shared db cannot be written."""
    cid = str(cid or "").strip()
    if not cid:
        raise CampaignError("no campaign id: set [campaign] id or run "
                            "`soc campaign new <id>`")
    bank = [key for key, _text in angle_bank(cfg, cid)]
    budget = angle_budget(cfg, cid)
    dep = ledger.deployment_key(cfg)
    db, path, problem = _open(write=True)
    if db is None:
        raise CampaignError(f"the shared campaign db is unavailable: {problem}")
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT angle, variant FROM variant_assignments"
                         " WHERE campaign=? AND deployment=?",
                         (cid, dep)).fetchone()
        usage = _usage_of(db, cid)
        now = time.time()
        if row is not None:
            angle = str(row["angle"])
            if angle in bank and usage.get(angle, 0) < budget:
                db.execute("COMMIT")
                return {"angle": angle, "variant": int(row["variant"]),
                        "shared_with": _shared_with(db, cid, angle, dep),
                        "reassigned": False}
            # saturated (or the definition dropped the angle): move to an
            # angle that still has room
            angle = _pick_angle(bank, usage, budget, db, cid, dep)
            variant = _variant_index(db, cid, angle)
            db.execute("UPDATE variant_assignments SET angle=?, variant=?,"
                       " assigned_at=? WHERE campaign=? AND deployment=?",
                       (angle, variant, now, cid, dep))
            db.execute("COMMIT")
            return {"angle": angle, "variant": variant,
                    "shared_with": _shared_with(db, cid, angle, dep),
                    "reassigned": True}
        # fresh assignment: an angle no other deployment uses yet, else the
        # one with the fewest assignments
        angle = _pick_angle(bank, usage, budget, db, cid, dep,
                            fresh_only=True)
        variant = _variant_index(db, cid, angle)
        db.execute("INSERT INTO variant_assignments(campaign, deployment,"
                   " angle, variant, assigned_at) VALUES(?,?,?,?,?)",
                   (cid, dep, angle, variant, now))
        db.execute("COMMIT")
        return {"angle": angle, "variant": variant,
                "shared_with": _shared_with(db, cid, angle, dep),
                "reassigned": False}
    except sqlite3.Error as e:
        try:
            db.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise CampaignError(f"{type(e).__name__}: {e}")
    finally:
        db.close()


def _pick_angle(bank, usage, budget, db, cid, dep, fresh_only=False):
    """The angle this deployment should speak under. For a fresh
    assignment an angle no other deployment uses yet (declaration order);
    otherwise the angle with the fewest assignments among those that still
    have room. Without a bank there is nothing to pick: "" it is."""
    if not bank:
        return ""
    assigned = {str(r["angle"]) for r in db.execute(
        "SELECT angle FROM variant_assignments"
        " WHERE campaign=? AND deployment<>?", (str(cid), dep)).fetchall()}
    counts = {str(r["angle"]): int(r["n"] or 0) for r in db.execute(
        "SELECT angle, COUNT(*) AS n FROM variant_assignments"
        " WHERE campaign=? GROUP BY angle", (str(cid),)).fetchall()}
    if fresh_only:
        for angle in bank:
            if angle not in assigned:
                return angle
    # prefer an angle with room, then the fewest assignments; declaration
    # order breaks ties
    best, best_key = None, None
    for angle in bank:
        has_room = usage.get(angle, 0) < budget
        key = (0 if has_room else 1, counts.get(angle, 0))
        if best is None or key < best_key:
            best, best_key = angle, key
    return best or bank[0]


def _variant_index(db, cid, angle):
    """How many deployments already speak under this angle (0 when none
    do). The variant index is what the prompt's diversity line reports."""
    row = db.execute("SELECT COUNT(*) AS n FROM variant_assignments"
                     " WHERE campaign=? AND angle=?",
                     (str(cid), angle)).fetchone()
    return int(row["n"] or 0)


def _shared_with(db, cid, angle, dep):
    """Deployment keys already assigned to this angle (excluding this one)."""
    rows = db.execute("SELECT deployment FROM variant_assignments"
                      " WHERE campaign=? AND angle=? AND deployment<>?"
                      " ORDER BY deployment", (str(cid), angle, dep)).fetchall()
    return [str(r["deployment"]) for r in rows]


def for_prompt(cfg):
    """`(text, data)` for the gen prompt — the campaign block, at the same
    layer as the briefing block (M7.2). Empty when this deployment declares
    no campaign. The block carries the current phase, this deployment's
    assigned angle and A/B variant, every angle's saturation budget (an
    angle that has used its budget stops appearing), the red-line words,
    and the lexical-diversity line when other deployments share the angle.
    It is background the draft is written in, never a script to recite."""
    cid = declared_id(cfg)
    if not cid:
        return "", {}
    _path, data, problems = resolve_definition(cfg, cid)
    bank = angle_bank(cfg, cid)
    budget = angle_budget(cfg, cid)
    phase = current_phase(cid)
    try:
        assignment = assign_variant(cfg, cid)
    except CampaignError:
        # the shared db is unreadable: still show what is readable, so the
        # draft at least knows the thesis and the red lines
        assignment = {"angle": "", "variant": 0, "shared_with": [],
                      "reassigned": False}
    usage = angle_usage(cid)
    angle = str(assignment.get("angle") or "")
    shared = [str(d) for d in (assignment.get("shared_with") or [])]
    lines = ["## campaign 敘事（背景：這個部署是一條共用敘事的一部分，"
             "不是要逐字唸的腳本）",
             f"標的：{data.get('ticker') or '?'} — 命題："
             f"{str(data.get('thesis') or '').strip()[:100]}"]
    script = phase_script(cfg, cid)
    if phase:
        lines.append(f"目前階段：{phase}；腳本順序：{' -> '.join(script)}")
    else:
        lines.append("目前階段：尚未進入（腳本："
                     f"{' -> '.join(script)}）")
    if angle:
        saturated = usage.get(angle, 0) >= budget
        line = (f"你的角度：{angle}（變體 {int(assignment.get('variant') or 0) + 1}）。"
                f"其他部署從別的角度寫，不要寫得像樣板。")
        if saturated:
            line += "這個角度的額度已用盡，能換說法就換。"
        lines.append(line)
        if shared:
            lines.append("其他部署也用這個變體，你必須換一個說法："
                         + "、".join(d[-12:] for d in shared[:6]))
    if bank:
        room = [f"{key} {usage.get(key, 0)}/{budget}"
                for key, _text in bank if usage.get(key, 0) < budget]
        if room:
            lines.append("各角度額度（用過/上限）：" + "、".join(room)
                         + "（額度用盡的角度不列出）")
    # M7.4: the prompt tells the writer the same words the gate holds on —
    # the definition's own redlines plus the jurisdiction's baseline, in one
    # order (one list, two readers).
    red = redline_words(data)
    if red:
        lines.append("紅線詞：避免 — " + "、".join(red))
    lines.append("命題與紅線詞不要照抄，用你自己人設的語氣寫。")
    text = "\n".join(lines)
    out = {"id": cid, "phase": phase, "script": list(script),
           "angle": angle, "variant": int(assignment.get("variant") or 0),
           "budget": budget, "usage": usage, "shared_with": shared,
           "reassigned": bool(assignment.get("reassigned")),
           "redlines": red, "ticker": str(data.get("ticker") or ""),
           "thesis": str(data.get("thesis") or ""), "problems": problems}
    return text, out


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
        jpath = journal_path(cfg, data)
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

def redline_doctor_row(cfg):
    """One `doctor` row (M7.4): how many red lines this deployment carries,
    and which of them also sit in data/sensitive_words.txt. The overlap is a
    warning and not a fault: a draft with one of those words is held twice —
    once as `sensitive_words`, once as `campaign.redline` — and an operator
    who did not know that reads a double reason as a bug."""
    cid = declared_id(cfg)
    if not cid:
        return {"name": "campaign redlines", "ok": True,
                "detail": "off — this deployment declares no [campaign] id, "
                          "so the red-line atom checks nothing",
                "problems": [], "warnings": [],
                "notes": ["declaring a campaign turns on campaign.redline: "
                          "the definition's redlines plus its jurisdiction's "
                          "statutory baseline"]}
    path, data, problems = resolve_definition(cfg, cid)
    if not path:
        return {"name": "campaign redlines", "ok": False,
                "detail": f"[campaign] id = {cid!r} but no definition file",
                "problems": [f"campaign {cid!r}: no definition file — the "
                             f"red-line atom cannot run"],
                "warnings": [], "notes": []}
    words = redline_words(data)
    juris = str(data.get("jurisdiction") or "").strip().lower()
    own = [str(w).strip() for w in (data.get("redlines") or [])
           if str(w).strip()]
    base = [w for w in words if w not in own]
    detail = (f"{cid}: {len(words)} red line word(s) — {len(own)} from the "
              f"definition, {len(base)} from the "
              f"{juris or '(undeclared)'} jurisdiction baseline")
    warns = []
    sensitive = {w.lower() for w in cfg.read_words()}
    overlap = [w for w in words if w.lower() in sensitive]
    if overlap:
        warns.append(f"{len(overlap)} red line word(s) also sit in "
                     f"data/sensitive_words.txt ({', '.join(overlap[:8])}"
                     f"{'...' if len(overlap) > 8 else ''}): a draft with one "
                     f"of them is held twice — once as sensitive_words, once "
                     f"as campaign.redline")
    return {"name": "campaign redlines", "ok": not problems,
            "detail": detail,
            "problems": [f"campaign definition {cid}: {p}" for p in problems],
            "warnings": warns,
            "notes": [] if juris in JURISDICTION_REDLINE_BASELINES else
                     [f"jurisdiction {juris or '(none)'} has no baseline table; "
                      f"only the definition's own redlines are checked"]}


def volume_doctor_row(cfg):
    """One `doctor` row (M7.4): the campaign's declared target volumes
    against the machine's shared soft cap — a preview, not enforcement. The
    [volumes] are declared goals (each deployment's own [limits] stays the
    cap, law 5); the matrix (M7.6) is what splits them across N deployments,
    and until it exists the definition's numbers are the only targets there
    are. The cap is read through `ledger.soft_state`, the same public answer
    the `shared soft cap` row gives."""
    cid = declared_id(cfg)
    if not cid:
        return {"name": "campaign volume", "ok": True,
                "detail": "off — no [campaign] id declared, so there are no "
                          "declared target volumes to preview",
                "problems": [], "warnings": [], "notes": []}
    path, data, problems = resolve_definition(cfg, cid)
    if not path:
        return {"name": "campaign volume", "ok": False,
                "detail": f"[campaign] id = {cid!r} but no definition file",
                "problems": [f"campaign {cid!r}: no definition file — the "
                             f"declared volumes cannot be previewed"],
                "warnings": [], "notes": []}
    raw = data.get("volumes")
    volumes = raw if isinstance(raw, dict) else {}
    per_phase = [(str(k), int(v)) for k, v in volumes.items()
                 if isinstance(v, (int, float)) and not isinstance(v, bool)]
    total = sum(n for _p, n in per_phase)
    phase = current_phase(cid)
    cur = next((n for p, n in per_phase if p == phase), 0)
    deps = 0
    db, _where, p2 = _open(write=False)
    if db is not None:
        try:
            row = db.execute("SELECT COUNT(DISTINCT deployment) AS d FROM "
                             "post_refs WHERE campaign=?", (cid,)).fetchone()
            deps = int(row["d"] or 0)
        except sqlite3.Error:
            pass
        finally:
            db.close()
    soft = ledger.soft_state(cfg)
    cap, cap_problem = soft["cap"], soft["cap_problem"]
    phase_label = phase or "(not entered)"
    detail = (f"{cid}: the script declares {total} post(s) across "
              f"{len(per_phase)} phase(s); current phase {phase_label} "
              f"targets {cur}; {deps} deployment(s) have posted under it")
    warns, notes = [], []
    if cap_problem:
        warns.append(f"$SOC_SOFT_CAP cannot be read ({cap_problem}), so the "
                     f"declared target cannot be judged against it")
    elif cap is None:
        notes.append("$SOC_SOFT_CAP is unset: there is no machine-wide day "
                     "total to preview against")
    elif cur > cap:
        warns.append(f"the current phase alone targets {cur} post(s), more "
                     f"than the machine's shared day cap {cap}: one day of "
                     f"this phase cannot be spent under the shared total — "
                     f"spread it over days or raise the cap")
    if cap is not None and total > cap and cur <= cap:
        notes.append(f"the whole script targets {total} post(s) — more than "
                     f"one day at cap {cap}, so the phases must span days "
                     f"(the cap is per day)")
    notes.append("per-deployment staggered targets arrive with the M7.6 "
                 "matrix; until then the definition's [volumes] are the only "
                 "declared goals, and each deployment's [limits] stays the "
                 "enforcement cap")
    if p2:
        notes.append(f"shared state unreadable: {p2}")
    return {"name": "campaign volume", "ok": not problems,
            "detail": detail,
            "problems": [f"campaign definition {cid}: {p}" for p in problems],
            "warnings": warns, "notes": notes}


# ------------------------------------------------------------------- M7.5
# Feedback: the attribution table (post references x price history x
# sentiment series), the fatigue finding feed, and the two deterministic
# self-pollution checks. Pure arithmetic on declared sources — no model, no
# second store, computed and thrown away (PLAN-army §4 M7.5).

# Effect windows in days (ARMY-EVIDENCE F1/F6): the effect lives on the post
# day and the day after, and +20 days is where the reversal shows. The
# minute windows are for intraday judgement and only mean anything when the
# journal history carries timestamps.
EFFECT_WINDOWS = (0, 1, 5, 20)
EFFECT_MINUTES = (5, 30, 60)

# Self-pollution defaults (ARMY-EVIDENCE F7). The detection side scores
# coordination with pairwise similarity above 0.8 (AIMM 2025), so the
# template-signature threshold defaults to that. The bot-share ceiling is
# conservative: a matrix louder than a third of the baseline discussion is
# no longer a signal among voices but the noise itself (Paydarzarnaghi &
# Rakowski 2025: bot share dilutes its own information effect). The
# definition's [pollution] table overrides either number.
POLLUTION_SIM_DEFAULT = 0.8
POLLUTION_SHARE_DEFAULT = 0.30
POLLUTION_RECENT_POSTS = 12


def pollution_settings(cfg, cid):
    """The [pollution] thresholds of one definition, defaults filled in."""
    _path, data, _problems = resolve_definition(cfg, cid)
    raw = (data or {}).get("pollution")
    raw = raw if isinstance(raw, dict) else {}
    return (_as_float(raw.get("max_sim"), POLLUTION_SIM_DEFAULT),
            _as_float(raw.get("max_share"), POLLUTION_SHARE_DEFAULT))


def _price_history(rows, ticker, problems, notes):
    """`(by_day, by_ts)` — price observations for one journal row.

    `history` is the optional additive journal field M7.5 reads: a list of
    price observations, each entry needing a positive `close` and dated by
    `date` ("YYYY-MM-DD"), `ts` (epoch seconds), or both. Malformed entries
    are named and skipped, never guessed (the screener's rule). `by_day`
    maps a date to the close declared for it (the last declaration wins);
    `by_ts` is a time-sorted list of (ts, close) pairs for the minute
    windows."""
    by_day, by_ts = {}, []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        if str(r.get("ticker") or "").strip() != ticker:
            continue
        hist = r.get("history")
        if hist is None:
            continue
        if not isinstance(hist, list):
            problems.append(f"journal row {ticker!r}: 'history' must be a "
                            f"list, got {type(hist).__name__}")
            continue
        for entry in hist:
            if not isinstance(entry, dict):
                problems.append(f"journal row {ticker!r}: history entry must "
                                f"be a table, got {type(entry).__name__}")
                continue
            close = entry.get("close")
            if isinstance(close, bool) or not isinstance(close, (int, float)) \
                    or float(close) <= 0:
                problems.append(f"journal row {ticker!r}: a history entry is "
                                f"missing a positive 'close'")
                continue
            day = str(entry.get("date") or "").strip()
            if day:
                try:
                    datetime.strptime(day, "%Y-%m-%d")
                except ValueError:
                    problems.append(f"journal row {ticker!r}: history date "
                                    f"{day!r} is not YYYY-MM-DD")
                    continue
                by_day[day] = float(close)
            ts = entry.get("ts")
            if isinstance(ts, (int, float)) and not isinstance(ts, bool):
                by_ts.append((float(ts), float(close)))
    by_ts.sort()
    return by_day, by_ts


def _day_lift(posts, by_day, tz, windows):
    """Percent change from the close BEFORE each post's day to the close N
    days later, averaged per window. "+0" is the post day's own move; "+20"
    is where the reversal shows (ARMY-EVIDENCE F1). A post whose window has
    no close counted yet sits in neither n nor the mean: a missing close is
    a gap, never a zero."""
    out = {}
    for n in windows:
        total, count = 0.0, 0
        for ts in posts:
            day = util.day_str(ts, tz)
            try:
                d = datetime.strptime(day, "%Y-%m-%d")
            except ValueError:
                continue
            base_day = ""
            for cand in by_day:
                if cand < day and (not base_day or cand > base_day):
                    base_day = cand
            if not base_day:
                continue
            base = by_day[base_day]
            target = (d + timedelta(days=n)).strftime("%Y-%m-%d")
            close = by_day.get(target)
            if close is None:
                continue
            total += (close - base) / base * 100.0
            count += 1
        out[f"+{n}"] = {"n": count, "mean_pct": round(total / count, 2)
                        if count else None}
    return out


def _minute_lift(posts, by_ts, minutes):
    """Percent change from the last observation at-or-before each post to
    the first observation at-or-after post + N minutes. Only meaningful
    when the history carries timestamps; without them every minute window
    stays None and the caller says so, rather than reporting a fake zero."""
    out = {f"{m}m": {"n": 0, "mean_pct": None} for m in minutes}
    if not by_ts:
        return out
    for m in minutes:
        total, count = 0.0, 0
        for ts in posts:
            before = None
            for t, c in by_ts:
                if t <= ts:
                    before = c
                else:
                    break
            if before is None or before <= 0:
                continue
            after = None
            want = ts + m * 60
            for t, c in by_ts:
                if t >= want:
                    after = c
                    break
            if after is None:
                continue
            total += (after - before) / before * 100.0
            count += 1
        out[f"{m}m"] = {"n": count, "mean_pct": round(total / count, 2)
                        if count else None}
    return out


def _sentiment_by_deployment(cfg, notes):
    """`{deployment: (mean, n)}` by read-only polling — the wind-curve shape:
    each deployment's samples stay in the database that wrote them. A
    database that is not here contributes a named note, never a zero."""
    out = {}
    for dep in ledger.cross_status(cfg).get("deployments", []):
        key = str(dep.get("deployment") or "")
        dbp = dep.get("db_path") or ""
        if not dbp or not Path(dbp).exists():
            continue
        try:
            con = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True,
                                  timeout=TIMEOUT_S)
            con.row_factory = sqlite3.Row
        except sqlite3.Error as e:
            notes.append(f"{key[-24:]}: cannot open its database, so its "
                         f"sentiment is unknown, not zero ({e})")
            continue
        try:
            try:
                rows = con.execute(
                    "SELECT score FROM sentiment_samples").fetchall()
            except sqlite3.Error:
                rows = []   # a db that predates M7.3 has no table yet
            scores = [float(r["score"] or 0.0) for r in rows]
            if scores:
                out[key] = (sum(scores) / len(scores), len(scores))
        finally:
            con.close()
    return out


def _group_sentiment(deps, sent):
    """(mean, n) pooled over the deployments that posted under one group,
    weighted by sample count; (None, 0) when there is no sample anywhere."""
    total_n, total_sum = 0, 0.0
    for d in deps:
        mean, n = sent.get(d, (None, 0))
        if n:
            total_n += n
            total_sum += mean * n
    if not total_n:
        return None, 0
    return round(total_sum / total_n, 3), total_n


def effect(cfg, cid, now=None):
    """M7.5: the attribution table — post references x price history x
    sentiment series, grouped by (angle, variant), pure arithmetic.

    Windows are +0/+1/+5/+20 days (the effect lives on the post day and the
    day after; +20 is where the reversal shows — ARMY-EVIDENCE F1/F6) plus
    5/30/60-minute windows when the journal history carries timestamps.
    Sources stay where they live (law 5): posts are references read from the
    shared db, prices come from the declared journal file, and sentiment is
    read by polling each posting deployment's own database. The A/B column
    compares variants: the angle and variant are the ones the post was
    recorded under (a reference stamped before M7.5 falls back to the
    deployment's current assignment, the same rule the budget reads)."""
    _path, data, problems = resolve_definition(cfg, cid)
    data = data if isinstance(data, dict) else {}
    ticker = str(data.get("ticker") or "").strip()
    out = {"campaign": str(cid), "ticker": ticker, "journal": "",
           "windows": [f"+{n}" for n in EFFECT_WINDOWS],
           "minute_windows": [f"{m}m" for m in EFFECT_MINUTES],
           "posts": 0, "groups": [], "notes": [],
           "problems": [f"campaign definition {cid}: {p}" for p in problems]}
    path = journal_path(cfg, data)
    out["journal"] = str(path)
    if not str(path):
        out["problems"].append("the campaign definition declares no "
                               "journal_path — prices come from that file")
        return out
    if not Path(path).exists():
        out["problems"].append(f"trade journal {path} does not exist — feed "
                               f"it the price observations the effect reads")
        return out
    rows, jproblem = load_journal(path)
    if jproblem:
        out["problems"].append(jproblem)
        return out
    by_day, by_ts = _price_history(rows, ticker, out["problems"], out["notes"])
    if not by_day and not by_ts:
        out["notes"].append(f"journal row {ticker or '?'} carries no usable "
                            f"'history' — lift stays unknown until price "
                            f"observations are fed (dates for the day "
                            f"windows, timestamps for the minute windows)")
    db, _where, p2 = _open(write=False)
    if db is None:
        out["problems"].append(f"shared campaign db unavailable: {p2}")
        return out
    groups_of = {}
    try:
        refs = db.execute(
            "SELECT p.deployment, p.ts,"
            " COALESCE(NULLIF(p.angle, ''), v.angle, '') AS angle,"
            " CASE WHEN p.variant >= 0 THEN p.variant"
            " ELSE COALESCE(v.variant, -1) END AS variant"
            " FROM post_refs p LEFT JOIN variant_assignments v"
            " ON v.campaign = p.campaign AND v.deployment = p.deployment"
            " WHERE p.campaign = ? ORDER BY p.ts", (str(cid),)).fetchall()
        for r in refs:
            key = (str(r["angle"] or ""), int(r["variant"]))
            groups_of.setdefault(key, []).append((str(r["deployment"] or ""),
                                                 float(r["ts"] or 0.0)))
    finally:
        db.close()
    out["posts"] = sum(len(v) for v in groups_of.values())
    sent = _sentiment_by_deployment(cfg, out["notes"])
    for (angle, variant), entries in sorted(groups_of.items()):
        ts_list = [t for _d, t in entries]
        deps = sorted({d for d, _t in entries})
        mean, n = _group_sentiment(deps, sent)
        out["groups"].append({
            "angle": angle, "variant": variant, "posts": len(entries),
            "deployments": deps,
            "lift": _day_lift(ts_list, by_day, cfg.tz, EFFECT_WINDOWS),
            "minutes": _minute_lift(ts_list, by_ts, EFFECT_MINUTES),
            "sentiment": {"mean": mean, "n": n}})
    return out


def fatigue(cfg, cid):
    """The angles past their saturation budget — the finding feed for
    `observe` (M7.5). The repetition curve is an inverted U (ARMY-EVIDENCE
    F4): past the sweet spot each extra exposure buys less trust, so the
    tool names the angle and the count, and the outside brain decides
    whether to move the script or raise [budget] on purpose."""
    budget = angle_budget(cfg, cid)
    usage = angle_usage(cid)
    return [{"angle": a, "used": n, "budget": budget}
            for a, n in sorted(usage.items()) if a and n > budget]


def pollution(cfg, cid, now=None):
    """The two deterministic self-pollution checks (M7.5, ARMY-EVIDENCE F7).

    1. Template signature: pairwise similarity between the recent posts of
       DIFFERENT deployments under this campaign, measured with the same
       Jaccard-of-n-grams the humanizer's duplicate guard uses. The
       detection side scores coordination at pairwise similarity above 0.8
       (AIMM 2025), which is the default here; the definition's
       [pollution] max_sim overrides it. Post text is read from each posting
       deployment's own database, read-only (law 5: the shared db holds
       references, never text); a database that is not here is a named gap.
    2. Bot share: the matrix's posts as a share of the target's baseline
       discussion. The baseline is read through `penetration` — one declared
       source, not a second number. Too many bots dilute their own signal
       (Paydarzarnaghi & Rakowski 2025); [pollution] max_share is the
       ceiling, and without a declared baseline the share has no
       denominator and stays unknown."""
    sim_max, share_max = pollution_settings(cfg, cid)
    out = {"campaign": str(cid), "max_sim": sim_max, "max_share": share_max,
           "posts_compared": 0, "pairs": [], "template_hit": False,
           "share": 0.0, "share_over": False, "notes": [], "problems": []}
    pen = penetration(cfg, cid)
    if pen["problem"]:
        out["problems"].append(pen["problem"])
    out["share"] = pen["ratio"]
    out["share_over"] = bool(pen["baseline"] > 0 and pen["ratio"] > share_max)
    if pen["baseline"] <= 0:
        out["notes"].append("no [penetration] baseline declared, so the bot "
                            "share has no denominator (posts are still "
                            "counted)")
    db, _where, p2 = _open(write=False)
    if db is None:
        out["problems"].append(f"shared campaign db unavailable: {p2}")
        return out
    try:
        refs = db.execute(
            "SELECT deployment, draft_id FROM post_refs WHERE campaign=?"
            " ORDER BY ts DESC, id DESC LIMIT ?",
            (str(cid), POLLUTION_RECENT_POSTS)).fetchall()
    finally:
        db.close()
    where_by_dep = {}
    for dep in ledger.cross_status(cfg).get("deployments", []):
        where_by_dep[str(dep.get("deployment") or "")] = \
            str(dep.get("db_path") or "")
    texts, noted = [], set()
    for r in refs:
        dep = str(r["deployment"] or "")
        dbp = where_by_dep.get(dep, "")
        if not dbp or not Path(dbp).exists():
            if dep not in noted:
                noted.add(dep)
                out["notes"].append(f"{dep[-24:]}: its database is not here, "
                                    f"so its posts cannot be compared")
            continue
        try:
            con = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True,
                                  timeout=TIMEOUT_S)
        except sqlite3.Error as e:
            out["notes"].append(f"{dep[-24:]}: cannot open its database "
                                f"({e})")
            continue
        try:
            row = con.execute("SELECT text FROM drafts WHERE id=?",
                              (int(r["draft_id"] or 0),)).fetchone()
        finally:
            con.close()
        if row is None or not str(row[0] or "").strip():
            out["notes"].append(f"{dep[-24:]} draft {r['draft_id']}: no text "
                                f"in its database")
            continue
        texts.append((dep, int(r["draft_id"]), str(row[0])))
    out["posts_compared"] = len(texts)
    grams = [(dep, did, dedup.ngrams(dedup.normalize(text)))
             for dep, did, text in texts]
    for i in range(len(grams)):
        for j in range(i + 1, len(grams)):
            d1, id1, g1 = grams[i]
            d2, id2, g2 = grams[j]
            if d1 == d2:
                # a deployment repeating itself is the humanizer's guard's
                # job (its max_sim is 0.6); this check is the matrix's
                continue
            sim = dedup.jaccard(g1, g2)
            if sim > sim_max:
                out["pairs"].append({"a": d1, "a_draft": id1, "b": d2,
                                     "b_draft": id2, "sim": round(sim, 3)})
    out["pairs"].sort(key=lambda p: -p["sim"])
    out["template_hit"] = bool(out["pairs"])
    return out


# ---------------------------------------------------------- M7.6: the matrix
# The trust ladder (ARMY-EVIDENCE F5/F7): mark2165 lurked for over a year
# before it erupted, and Cyabra shows registration times clustered in a
# narrow window are themselves a tell. So the matrix staggers the creation
# fields across N deployments, and an account younger than RAMP_DAYS is
# observer-only inside the campaign: it patrols, reads and its sentiment
# sample feeds the radar, but it does not open gen work orders. Promotion
# is the operator backdating `created` (or waiting the days out) — a human
# editing their own declared number, the one lever law 1 allows.

RAMP_DAYS = 7

# The persona tier of each slot and how much of the daily total it carries:
# the command sets the narrative (few, longer posts), the amplify spreads
# it, the cannon adds volume. The weight only sizes the cap split.
TIER_WEIGHTS = {"command": 1, "amplify": 2, "cannon": 3}


def ramp_status(cfg, now=None):
    """The trust ladder's answer for this deployment (M7.6).

    One of "", "new", "ramping", "ready" (新號／養成中／可用). "" = no
    ladder in play: the deployment declares no campaign, or declares one
    with no `created` date, so there is no account age to judge and the
    pipeline behaves exactly as it did before the ladder existed. An
    unreadable date counts as "new" — the conservative side: an account
    nobody can date does not get to draft until somebody fixes the line.
    """
    if not declared_id(cfg):
        return ""
    created = str((getattr(cfg, "campaign", None) or {}).get("created")
                  or "").strip()
    if not created:
        return ""
    try:
        born = datetime.strptime(created, "%Y-%m-%d").date()
    except ValueError:
        return "new"
    today = datetime.strptime(util.day_str(now, cfg.tz), "%Y-%m-%d").date()
    return _ramp_from_age((today - born).days)


def _ramp_from_age(age):
    """The ladder's status for an account `age` days old."""
    if age <= 0:
        return "new"
    return "ramping" if age < RAMP_DAYS else "ready"


def _tier_for(i, n):
    """The persona tier of slot i of an n-slot matrix: the first slot is
    the command, the next quarter (at least one when there is room) are
    amplify, and the rest — the volume — are cannon."""
    if i == 0:
        return "command"
    amp = min(max(1, n // 4), max(n - 1, 0))
    return "amplify" if i <= amp else "cannon"


def _split_caps(total, weights):
    """Split `total` across slots proportional to their tier weights by the
    largest-remainder method: the pieces add up to exactly `total` (a split
    that silently lost posts would understate the declared target), and no
    piece misses its share by more than one."""
    w_total = sum(weights)
    if total <= 0 or w_total <= 0:
        return [0] * len(weights)
    base = [total * w // w_total for w in weights]
    rest = total - sum(base)
    order = sorted(range(len(weights)),
                   key=lambda i: (-(total * weights[i] % w_total), i))
    for i in order[:rest]:
        base[i] += 1
    return base


def _config_text(name, platform, cid, tier, created, cap, hours, tz, locale):
    """The generated config.toml of one matrix slot. Fake bindings on
    purpose: the whole array rehearses offline (no_send + fake pack,
    PLAN-army §6), and the operator rebinds [read]/[write] before anything
    goes on the wire. No platform facts: container grammar stays in the
    pack, so no scope rows are written here either."""
    if cap is None:
        cap_block = ("# no daily target declared anywhere yet (no $SOC_SOFT_CAP,\n"
                     "# no phase target): the shipped cap stands until you\n"
                     "# declare one\n")
    else:
        cap_block = (f"# daily send total for this slot: the matrix split the\n"
                     f"# binding number across the slots by tier weight (law 5:\n"
                     f"# the target lives in each deployment's own [limits])\n"
                     f"daily_comment_cap = {cap}\n")
    return f'''# generated by `soc campaign matrix` — slot {name}, campaign {cid}.
# Pure scaffolding, no platform facts: the fake bindings rehearse the whole
# array offline; rebind [read]/[write] to the real providers before anything
# goes on the wire, and add scopes with `soc scope add`.
identity = "{name}"
tz = "{tz}"
locale = "{locale}"

[platform]
id = "{platform}"

[campaign]
id = "{cid}"
# trust ladder: command sets the narrative, amplify spreads it, cannon adds
# volume; the tier weights this slot's share of the daily total
tier = "{tier}"
# staggered creation date (a narrow registration window is itself a tell).
# An account younger than {RAMP_DAYS} days is observer-only: it patrols and
# reads, it does not draft. Promote by backdating this line, or by waiting
# the days out.
created = "{created}"

[read]
feed = "fake"
comments = "fake"
replies = "fake"
profile = "fake"

[write]
comment = "fake"
reply = "fake"
post = "fake"

[limits]
{cap_block}# staggered wake window so the accounts are not synchronized
# (simultaneous activity is the tell)
active_hours = "{hours}"
'''


def matrix(cfg, *, personas=1, platform="", days=7, out=None, now=None):
    """Generate N deployment folders from this campaign's definition (M7.6).

    Pure file generation, no platform facts: each folder gets a config.toml
    (campaign id, persona tier, staggered active_hours and daily cap,
    staggered creation date), a byte copy of the definition in its own
    state/campaigns so the folder passes `doctor` on its own, and nothing
    else — `soc init` and the operator's consent fill in the rest. The caps
    split the number that binds: the machine's soft cap when one is declared
    and the phase target fits under it, otherwise the campaign's current
    phase target, otherwise nothing (the shipped cap stands). Existing
    folders are kept byte-for-byte: the matrix adds slots, it never edits
    the deployments that are already running.
    """
    cid = declared_id(cfg)
    if not cid:
        raise CampaignError("this deployment declares no campaign: set "
                            "[campaign] id or run `soc campaign new <id>` "
                            "first — the matrix is generated from the "
                            "campaign definition")
    path, data, problems = resolve_definition(cfg, cid)
    if not path:
        raise CampaignError(f"campaign {cid!r}: no definition file — run "
                            f"`soc campaign new {cid}` first")
    if problems:
        raise CampaignError(f"campaign definition {cid}: {problems[0]}")
    personas = int(personas)
    if personas < 1:
        raise CampaignError("--personas must be at least 1")
    days = int(days)
    if days < 1:
        raise CampaignError("--days must be at least 1")
    platform = str(platform or getattr(cfg, "platform", "") or "facebook").strip()
    out_dir = Path(out).expanduser() if out else Path(cfg.paths.repo) / "matrix"
    if out_dir.exists() and not out_dir.is_dir():
        raise CampaignError(f"{out_dir} exists and is not a directory")

    soft = ledger.soft_state(cfg)
    cap, cap_problem = soft["cap"], soft["cap_problem"]
    volumes = data.get("volumes")
    per_phase = {str(k): int(v) for k, v in (volumes or {}).items()
                 if isinstance(v, (int, float)) and not isinstance(v, bool)}
    cur = per_phase.get(current_phase(cid), 0)

    notes = []
    if cap_problem:
        notes.append(f"$SOC_SOFT_CAP cannot be read ({cap_problem}), so the "
                     f"caps split the declared target instead")
    if cap is None and not cap_problem:
        notes.append("$SOC_SOFT_CAP is unset: the caps split the campaign's "
                     "current phase target, with no machine-wide day total "
                     "holding them under")
    if cap is not None and cur > cap:
        notes.append(f"the current phase target ({cur} post(s)) is more than "
                     f"the machine's day cap ({cap}): the caps split the cap "
                     f"instead, and `doctor`'s campaign volume row already "
                     f"warns about the overshoot")
    # The basis the caps split: the declared target when it fits under the
    # machine's cap, the machine's cap when it binds, nothing when neither
    # declares a number.
    if cap is None:
        basis = cur
    elif cur > 0 and cur <= cap:
        basis = cur
    else:
        basis = cap
    if basis > 0:
        caps = _split_caps(basis, [TIER_WEIGHTS[_tier_for(i, personas)]
                                   for i in range(personas)])
    elif cap == 0:
        caps = [0] * personas
    else:
        caps = [None] * personas
        notes.append("no daily target is declared anywhere yet: the slots "
                     "keep the shipped daily cap until one of them declares "
                     "a number")

    today = datetime.strptime(util.day_str(now, cfg.tz), "%Y-%m-%d").date()
    slots = []
    for i in range(personas):
        name = f"{cid}-{i + 1:02d}"
        folder = out_dir / name
        cfg_path = folder / "config.toml"
        kept = cfg_path.exists()
        # staggered creation: the oldest slot is days-1 days old, the newest
        # is today, as evenly as N days allows (N > days repeats dates — a
        # same-day batch is not the narrow-window tell the ladder guards)
        days_ago = (days - 1) - (days - 1) * i // max(personas - 1, 1)
        born = today - timedelta(days=days_ago)
        tier = _tier_for(i, personas)
        start = (i * 24 // personas) % 24
        hours = f"{start:02d}:00-{(start + 12) % 24:02d}:00"
        if not kept:
            folder.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text(
                _config_text(name, platform, cid, tier, born.isoformat(),
                             caps[i], hours, cfg.tz, cfg.locale),
                encoding="utf-8")
            # a byte copy of the definition so the slot's own doctor finds
            # it: every deployment carries its own copy (law 5), and the
            # phase lives in the shared db, not in the file
            defs = folder / "state" / "campaigns"
            defs.mkdir(parents=True, exist_ok=True)
            target = defs / f"{cid}.toml"
            if not target.exists():
                target.write_bytes(Path(path).read_bytes())
        slots.append({"slot": name, "path": str(folder), "tier": tier,
                      "created": born.isoformat(), "age_days": days_ago,
                      "ramp": _ramp_from_age(days_ago),
                      "daily_cap": caps[i], "active_hours": hours,
                      "kept": kept})
    if kept_any := any(s["kept"] for s in slots):
        notes.append("slots whose config.toml already existed were kept "
                     "byte-for-byte; re-run after deleting one to regenerate "
                     "it")
    return {"campaign": cid, "out": str(out_dir), "personas": personas,
            "days": days, "platform": platform, "slots": slots,
            "notes": notes, "soft_cap": cap,
            "cap_total": sum(c for c in caps if c is not None)}
