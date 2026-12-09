"""Data upkeep: how long the tool remembers what it scraped.

Two things were missing before this existed, and both bite a deployment that
runs for a month: the raw payload of every event is kept forever, and the
append-only JSONL streams are never trimmed — so `state/facebook.db` and
`state/audit.jsonl` grow without anybody deciding how much memory that costs.

Retention is deliberately two knobs, not one:

  * `events_days` clears the raw provider payload of an OLD event but keeps
    the skeleton row (who, what, when, where, what we decided). Deleting the
    row would break `facebook trace`, and "what did we reply to last month?" is
    the question operators actually ask.
  * `audit_days` decides how much of the send/work history is kept, which is
    what `gap_audit_cv` measures — the pacing evidence needs weeks, not years.

`0` means keep forever in every knob, so "never throw anything away" is a
setting and not a rebuild.
"""

import json
import time
from pathlib import Path

from .util import day_str

PRUNE_KEY = "prune_last_day"
# a round may be appending right now; only rewrite a log another process
# could still be holding if it has been quiet, or the appended line would
# land in the inode we just replaced and vanish
QUIET_S = 15.0


def _cutoff(days):
    days = int(days or 0)
    return time.time() - days * 86400.0 if days > 0 else None


def trim_jsonl(path, days, quiet_s=QUIET_S):
    """Rewrite one append-only log keeping only its last `days`.

    Returns a dict, or None when there was nothing to do. Returns
    {"skipped": "..."} when the file looks busy, because losing one audit
    line to a prune that raced a live round is a bad trade.
    """
    path = Path(path)
    if not path.exists():
        return {"kept": 0, "dropped": 0}
    cutoff = _cutoff(days)
    if cutoff is None:
        return {"kept": None, "dropped": 0, "note": "keep forever"}
    try:
        age = time.time() - path.stat().st_mtime
        if age < quiet_s:
            return {"skipped": f"written {age:.0f}s ago; try again when no "
                               f"round is running"}
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as e:
        return {"skipped": str(e)}
    keep, dropped = [], 0
    for line in lines:
        if not line.strip():
            continue
        stamp = None
        try:
            stamp = float(json.loads(line).get("ts") or 0)
        except ValueError:
            stamp = None                      # unparseable: keep it, cheap
        if stamp and stamp < cutoff:
            dropped += 1
        else:
            keep.append(line)
    if not dropped:
        return {"kept": len(keep), "dropped": 0}
    tmp = path.with_name(path.name + ".pruning")
    try:
        tmp.write_text("\n".join(keep) + ("\n" if keep else ""),
                       encoding="utf-8", newline="\n")
        Path(path).replace(tmp)                # atomic on win + posix
    except OSError as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        return {"skipped": str(e)}
    return {"kept": len(keep), "dropped": dropped}


def over_budget(cfg):
    """True when the database grew past what the operator allowed."""
    limit = float(cfg.retention.get("max_db_mb", 0) or 0)
    if limit <= 0:
        return False, 0
    try:
        size = Path(cfg.paths.db).stat().st_size
    except OSError:
        return False, 0
    return size > limit * 1024 * 1024, size


def prune(cfg, st, retention=None, why="scheduled"):
    """Do the sweeps. `retention` overrides cfg.retention for one call, which
    is what `facebook db prune --days` uses to rehearse a different policy."""
    r = dict(cfg.retention)
    if retention:
        r.update({k: v for k, v in dict(retention).items() if v is not None})
    before = Path(cfg.paths.db).stat().st_size if Path(cfg.paths.db).exists() \
        else 0
    forced, size = over_budget(cfg)
    if forced and not retention:
        # over budget: tighten by force rather than silently growing again,
        # and say so in the report — nobody wants a mystery disk hog
        r = {"events_days": min(int(r.get("events_days") or 1), 1),
             "drafts_days": min(int(r.get("drafts_days") or 7), 7),
             "audit_days": min(int(r.get("audit_days") or 14), 14),
             "max_db_mb": r.get("max_db_mb")}
    # the bill is taken BEFORE the sweep. `payload_bytes` is how much raw
    # payload this prune is about to throw away; counted afterwards it came
    # back 0 every time — the payloads it was summing were already cleared —
    # so `facebook db prune` looked like it had freed nothing when it had just
    # freed the biggest thing in the file.
    info = st.prunable(r)
    out = {"ran": True, "why": why, "day": day_str(tz=cfg.tz),
           "forced_by_size": bool(forced), "retention": dict(r),
           "cleared_payloads": st.clear_old_payload(r.get("events_days", 0)),
           "deleted_drafts": st.delete_old_drafts(r.get("drafts_days", 0)),
           "payload_bytes": int(info.get("payload_bytes") or 0),
           "draft_rows_at_risk": int(info.get("draft_rows") or 0),
           "logs": {}}
    for label, path, days in (("audit", cfg.paths.audit_log,
                               r.get("audit_days", 0)),
                              ("work", cfg.paths.work_log,
                               r.get("audit_days", 0)),
                              ("events", cfg.paths.events_log,
                               r.get("events_days", 0))):
        got = trim_jsonl(path, days)
        out["logs"][label] = got if got is not None else {"kept": 0,
                                                          "dropped": 0}
    after = Path(cfg.paths.db).stat().st_size if Path(cfg.paths.db).exists() \
        else 0
    out["size_before_bytes"], out["size_after_bytes"] = before, after
    st.kv_set(PRUNE_KEY, day_str(tz=cfg.tz))
    _audit(cfg, out)
    return out


def prune_maybe(cfg, st, force=False):
    """Once per day (on the calendar the deployment uses, i.e. [tz]), plus
    whenever the database is over budget."""
    today = day_str(tz=cfg.tz)
    forced, _size = over_budget(cfg)
    if not force and st.kv_get(PRUNE_KEY) == today and not forced:
        return {"ran": False, "day": today,
                "note": "already pruned today; `@PROG@ db prune` runs it now"}
    return prune(cfg, st, why="forced" if force else (
        "over budget" if forced and st.kv_get(PRUNE_KEY) == today else
        "scheduled"))


def preview(cfg, st, retention=None):
    """What a prune WOULD do, for `facebook db prune --dry-run`."""
    r = dict(cfg.retention)
    if retention:
        r.update({k: v for k, v in dict(retention).items() if v is not None})
    info = st.prunable(r)
    logs = {}
    for label, path, days in (("audit", cfg.paths.audit_log,
                               r.get("audit_days", 0)),
                              ("work", cfg.paths.work_log,
                               r.get("audit_days", 0)),
                              ("events", cfg.paths.events_log,
                               r.get("events_days", 0))):
        logs[label] = _count_old(path, days)
    forced, size = over_budget(cfg)
    return {"dry_run": True, "retention": dict(r), "cleared_payloads":
            info["events_raw_rows"], "payload_bytes": info["payload_bytes"],
            "deleted_drafts": info["draft_rows"], "logs": logs,
            "size_bytes": size or (Path(cfg.paths.db).stat().st_size
                                   if Path(cfg.paths.db).exists() else 0),
            "over_budget": forced,
            "note": ("0 in a knob = keep forever, so that bucket is not "
                     "touched" if 0 in [int(r.get(k, 0) or 0) for k in
                                        ("events_days", "drafts_days",
                                         "audit_days")] else
                     "run `@PROG@ db prune` without --dry-run to do it")}


def _count_old(path, days):
    path = Path(path)
    cutoff = _cutoff(days)
    if not path.exists():
        return {"kept": 0, "dropped": 0}
    if cutoff is None:
        return {"kept": None, "dropped": 0, "note": "keep forever"}
    kept = dropped = 0
    try:
        for line in path.read_text(encoding="utf-8",
                                   errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                stamp = float(json.loads(line).get("ts") or 0)
            except ValueError:
                stamp = None
            if stamp and stamp < cutoff:
                dropped += 1
            else:
                kept += 1
    except OSError as e:
        return {"skipped": str(e)}
    return {"kept": kept, "dropped": dropped}


def _audit(cfg, out):
    """Say what was thrown away in the work stream, so a later question about
    "why is March missing" has an answer with a timestamp on it."""
    try:
        with open(cfg.paths.work_log, "a", encoding="utf-8",
                  newline="\n") as f:
            f.write(json.dumps({"event": "prune", "ts": time.time(),
                                "day": out["day"],
                                "cleared_payloads": out["cleared_payloads"],
                                "deleted_drafts": out["deleted_drafts"],
                                "logs": {k: (v or {}).get("dropped")
                                         for k, v in out["logs"].items()},
                                "size_bytes": out["size_after_bytes"],
                                "forced_by_size": out["forced_by_size"]},
                               ensure_ascii=False) + "\n")
    except OSError:
        pass
