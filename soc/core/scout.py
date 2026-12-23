"""Scout: patrol the scope, normalise what it sees, open work orders.

Purely deterministic — the scout never decides anything about content; it
only turns provider rows into events (dedup by content key) and opens the
triage order for the brain to judge. Nothing here calls an LLM.

Three tempo controls, all randomized, because "every patrol exactly on the
hour" is a tell:
  * per-container patrol gap (log-normal, [scout] patrol_median_s/floor_s),
  * a jittered pause *between* fetches inside one patrol
    ([scout] inter_fetch_s = "20-75"),
  * an active-hours window for patrolling itself ([scout] active_hours).

Replies/mentions are patrolled without a scope filter (someone can mention
you on your own wall, outside any group), and the send-time scope guard in
soc.core.writers is what keeps the eventual reply inside your containers.
"""

import random
import time

from . import flow, notables, notify
from .providers.base import Target
from .shared.audit import AuditLog
from .shared.pacing.lognormal import LogNormalInterval
from .shared.pacing.windows import ActiveWindow
from .util import norm_name, rnd_range, trunc


def _is_stale(row, max_age_days, now=None):
    """True when the row's own timestamp is older than the patrol window.

    Rows without a usable ts (0/missing — some providers cannot date a
    card) are kept: an unknown age is not evidence of age. The window is
    the operator's relevance horizon ([scout] max_age_days, default 5;
    0 disables it), independent of the gate's reply window, which governs
    stored events instead of what patrol picks up.
    """
    days = float(max_age_days or 0)
    if days <= 0:
        return False
    ts = float(row.get("ts") or 0)
    if not ts:
        return False
    return ts < (time.time() if now is None else now) - days * 86400


class Scout:
    def __init__(self, cfg, st, readers, sleep_fn=time.sleep, rng=None):
        self.cfg = cfg
        self.st = st
        self.readers = readers
        self._sleep = sleep_fn
        self.rng = rng or random.Random()
        self.log = AuditLog(str(cfg.paths.events_log))
        self.interval = LogNormalInterval(
            float(cfg.scout["patrol_median_s"]), float(cfg.scout["gap_sigma"]),
            floor_s=float(cfg.scout["floor_s"]))
        self.window = None
        try:
            self.window = ActiveWindow(hours=cfg.scout["active_hours"],
                                       tz=cfg.tz)
        except (ValueError, KeyError) as e:
            self.window_error = f"[scout] active_hours {cfg.scout['active_hours']!r}: {e}"
        else:
            self.window_error = ""

    # ------------------------------------------------------------------ util
    def _ignored(self, row):
        """Names/fragments the operator stopped caring about (a departed
        page, a bot farm). Notification patrol is not scope-limited, so
        this list is what keeps it out of the event store. Our own
        account(s) (notables category=self) are ignored first, before
        they can become events to answer."""
        if notables.is_self(self.st, row.get("author") or "",
                            row.get("author_url") or ""):
            return "self"
        for needle in (self.cfg.scout.get("ignore_authors") or []):
            n = str(needle)
            if n and (n in (row.get("author") or "")
                      or n in (row.get("text") or "")):
                return n
        return ""

    def _due(self, container, force=False):
        if force:
            return True
        return time.time() >= float(container.get("next_patrol_at") or 0)

    def _target(self, container):
        return Target(url=container.get("url") or "",
                      container=container.get("key") or "",
                      external_id=container.get("fb_id") or "")

    # ---------------------------------------------------------------- patrol
    def patrol(self, force=False, with_replies=None, dry=False,
               only_containers=None):
        """One patrol pass. Returns a summary dict (never raises)."""
        out = {"patrolled": [], "events_new": 0, "orders_opened": 0,
               "ignored": 0, "stale": 0, "errors": [], "replies": None,
               "dry": dry,
               "skipped": [], "expired_events": 0, "read_budget_left":
                   self.readers.budget_left(), "stopped": "",
               "stop_kind": ""}
        out["expired_events"] = self.st.expire_old_events(
            float(self.cfg.gate.get("reply_window_h", 48.0) or 48.0))
        self.st.expire_stale(float(self.cfg.work.get("stale_claim_h", 4.0)))
        if self.window_error:
            out["errors"].append(self.window_error)
        if not force and self.window and not self.window.allowed(time.time()):
            out["skipped"].append({"why": "outside [scout] active_hours",
                                   "until": self.window.next_open(
                                       time.time())})
            return out
        if self.readers.stop_reason() and not force:
            out["stopped"] = self.readers.stop_reason()
            out["stop_kind"] = ("budget" if "budget" in out["stopped"]
                                else "unavailable")
            out["skipped"].append({"why": out["stopped"]})
            return out

        containers = [c for c in self.st.containers(enabled_only=True)
                      if not only_containers or c["id"] in only_containers]
        if not containers:
            out["skipped"].append({"why": "scope is empty — @PROG@ scope add "
                                          "<url> (a container you own or "
                                          "have joined)"})
        # Which container gets visited first is itself a signature: the same
        # first container every morning is a clock pattern, and a patrol that
        # always walks the scope in list order reads as a scheduler. Only due
        # containers are actually fetched, so shuffling costs nothing.
        self.rng.shuffle(containers)
        cap = int(self.cfg.scout.get("max_new_events_per_fetch") or 25)
        first = True
        for c in containers:
            if not self._due(c, force):
                out["skipped"].append({"key": c["key"],
                                       "why": "not due yet",
                                       "next_patrol_at":
                                           c.get("next_patrol_at")})
                continue
            if not first:
                pause = rnd_range(self.rng, self.cfg.scout.get(
                    "inter_fetch_s"), (20.0, 75.0))
                if not dry and self._sleep is not None:
                    self._sleep(pause)
            first = False
            entry = self._patrol_container(c, dry, cap)
            out["patrolled"].append(entry)
            out["events_new"] += entry["new"]
            out["orders_opened"] += entry["orders"]
            out["ignored"] += entry["ignored"]
            out["stale"] += entry.get("stale", 0)
            if entry.get("error") and not entry.get("stopped"):
                out["errors"].append(f"{c['key']}: {entry['error']}")
            if entry.get("stopped"):
                out["stopped"] = entry["error"]
                out["stop_kind"] = entry.get("stop_kind") or "unavailable"
                break
        if with_replies is None:
            with_replies = bool(self.cfg.scout.get("replies", True))
        if with_replies and not (out["stopped"] and not force):
            out["replies"] = self._patrol_replies(dry, cap, force)
            out["events_new"] += out["replies"]["new"]
            out["orders_opened"] += out["replies"]["orders"]
            out["ignored"] += out["replies"]["ignored"]
            out["stale"] += out["replies"].get("stale", 0)
            if out["replies"].get("stopped") and not out["stopped"]:
                out["stopped"] = out["replies"]["error"]
                out["stop_kind"] = out["replies"].get("stop_kind") or "budget"
        out["read_budget_left"] = self.readers.budget_left()
        self.log.write({"event": "scout_round", "containers":
                        len(out["patrolled"]), "new_events":
                            out["events_new"], "orders":
                            out["orders_opened"], "ignored": out["ignored"],
                        "stale": out["stale"],
                        "errors": out["errors"], "dry": dry,
                        "budget_left": out["read_budget_left"]})
        return out

    def _patrol_container(self, c, dry, cap):
        entry = {"id": c["id"], "key": c["key"], "rows": 0, "new": 0,
                 "orders": 0, "ignored": 0, "stale": 0, "error": "",
                 "stopped": False, "cursor": ""}
        res = self.readers.read("feed", self._target(c), limit=cap * 2,
                                force=bool(dry))
        entry["cursor"] = res.cursor
        if res.error:
            entry["error"] = res.error
            entry["stopped"] = bool(res.stopped)
            entry["stop_kind"] = getattr(res, "kind", "") or (
                "budget" if res.stopped else "unavailable")
            if res.stopped and entry["stop_kind"] == "budget":
                # the agent must know reads stopped today: read volume is a
                # detection signal, so hammering is the wrong reaction
                notify.queue(self.st, "read_budget",
                             f"Patrol of {c['key']} stopped: {res.error}")
            if not res.stopped:
                self.log.write({"event": "scout_error", "container_id":
                                c["id"], "key": c["key"], "error": res.error})
            self.st.touch_patrol(c["id"], time.time() + self.interval.sample()
                                 / 2, rows=0, error=res.error)
            return entry
        rows = res.rows[:cap * 2]
        entry["rows"] = len(rows)
        for row in rows:
            why = self._ignored(row)
            if why:
                entry["ignored"] += 1
                self.log.write({"event": "scout_ignored", "container_id":
                                c["id"], "why": why,
                                "author": trunc(row.get("author") or "", 60)})
                continue
            if _is_stale(row, self.cfg.scout.get("max_age_days")):
                entry["stale"] += 1
                self.log.write({"event": "scout_stale", "container_id":
                                c["id"], "key": c["key"],
                                "author": trunc(row.get("author") or "", 60),
                                "ts": row.get("ts")})
                continue
            if dry:
                entry["new"] += 1
                entry["orders"] += 1
                continue
            eid, created = self.st.add_event(row, container_id=c["id"])
            if not created:
                continue
            entry["new"] += 1
            self.log.write({"event": "event_new", "event_id": eid,
                            "kind": row.get("kind"), "container_id": c["id"],
                            "author": trunc(row.get("author") or "", 60),
                            "excerpt": trunc(row.get("text") or "", 120)})
            ev = self.st.event(eid) or dict(row, id=eid)
            oid, opened = flow.open_triage(self.st, self.cfg, ev, c)
            if opened:
                entry["orders"] += 1
            if entry["new"] >= cap:
                break
        next_at = time.time() + self.interval.sample()
        if not dry:
            self.st.touch_patrol(c["id"], next_at, rows=entry["rows"])
        entry["next_patrol_at"] = next_at
        return entry

    def _patrol_replies(self, dry, cap, force=False):
        entry = {"rows": 0, "new": 0, "orders": 0, "ignored": 0, "stale": 0,
                 "error": "", "stopped": False}
        res = self.readers.read("replies", Target(),
                                limit=int(self.cfg.scout.get("reply_limit")
                                          or 25), force=bool(force))
        if res.error:
            entry["error"] = res.error
            entry["stopped"] = bool(res.stopped)
            entry["stop_kind"] = getattr(res, "kind", "") or (
                "budget" if res.stopped else "unavailable")
            if res.stopped:
                notify.queue(self.st, "read_budget",
                             f"Reply patrol stopped: {res.error}")
            return entry
        entry["rows"] = len(res.rows)
        seen_repliers = set()
        for row in res.rows:
            why = self._ignored(row)
            if why:
                entry["ignored"] += 1
                continue
            if _is_stale(row, self.cfg.scout.get("max_age_days")):
                entry["stale"] += 1
                continue
            if dry:
                entry["new"] += 1
                continue
            row = dict(row)
            row.setdefault("kind", "notification")
            eid, created = self.st.add_event(row, container_id=None)
            if not created:
                continue
            entry["new"] += 1
            # M7.3 influence: a reply from a known notable is deterministic
            # evidence of that notable's reach. Only newly observed replies are
            # counted (a re-patrol of the same row does not double-count), and
            # a stranger is not promoted to a notable by replying. reply_count
            # grows with every reply they write; replier_count grows only when
            # they are a distinct replier we have not seen yet, so the command
            # layer (total reach) and the amplify layer (distinct amplifiers)
            # stay separately measured.
            author = row.get("author") or ""
            hit = self.st.notable(author, row.get("person_url") or "") \
                if author else None
            if hit:
                nn = norm_name(author)
                distinct = nn not in seen_repliers
                seen_repliers.add(nn)
                # record against the stored row's own name/url so the
                # counter lands on the exact row `notable()` resolved, even
                # when the seed left its profile url empty.
                notables.record_influence(
                    self.st, hit.get("name") or author,
                    hit.get("url") or "",
                    replies=1, repliers=1 if distinct else 0)
            self.log.write({"event": "event_new", "event_id": eid,
                            "kind": row.get("kind"), "container_id": None,
                            "author": trunc(row.get("author") or "", 60),
                            "excerpt": trunc(row.get("text") or "", 120)})
            ev = self.st.event(eid) or row
            _oid, opened = flow.open_triage(self.st, self.cfg, ev, None)
            if opened:
                entry["orders"] += 1
        return entry
