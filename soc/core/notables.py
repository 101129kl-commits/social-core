"""Notables list (公眾人物庫) — the safety net under every reply.

A confirmed public/political figure must never get an auto-drafted reply:
the verdict is forced to manual and a human is told. The list is an asset
and a liability at the same time — false positives hold every draft for
approval, which is worse than having no list at all, so entries carry
status + confidence + evidence and go stale (AI_4 curates `--stale-d`).

  notable         公眾人物 (confirmed, evidence attached)
  public_person   official/person with a page
  watch           suspicious, unverified
  verified_normal looked into, ordinary person

One category carries operational meaning beyond the status: `self` marks
the operator's OWN logged-in account (or a Page they manage), registered
with status verified_normal and evidence naming the operator as source.
The scout never stores self-authored rows as events, triage is never
opened for them, and a stray gen order closes itself at answer time —
the tool does not draft replies to its own operator.
"""

from time import time

CONFIRMED = ("notable", "public_person")
STALE_DEFAULT_D = 30
RESEARCH_STATUSES = ("", "unknown")


def check(st, name, url=""):
    """-> (status, row). status '' / 'unknown' means no verified entry."""
    row = st.notable(name, url)
    if not row:
        return "unknown", None
    return (row.get("status") or "unknown"), row


def upsert(st, name, status, url="", category="", confidence=0.0,
           evidence="", event_id=None):
    """Store a research conclusion. status is validated so a typo cannot
    quietly turn into 'everything must be approved'."""
    if status not in CONFIRMED + ("watch", "verified_normal"):
        raise ValueError(
            f"--notable-status must be one of "
            f"{'|'.join(CONFIRMED + ('watch', 'verified_normal'))}, "
            f"got {status!r}")
    if status in CONFIRMED and not (evidence or confidence):
        raise ValueError(f"a {status} entry needs --evidence or "
                         f"--confidence: a name alone is not proof")
    nid = st.upsert_notable(name, status, url=url, category=category,
                            confidence=confidence, evidence=evidence,
                            event_id=event_id)
    return nid


def record_influence(st, name, url="", replies=0, repliers=0):
    """Add patrol-observed engagement to a notable's influence counters.

    Returns how many rows were updated (0 = no such notable, so the evidence
    did not land). Deterministic evidence only: patrol saw these replies and
    repliers, and the numbers are stored as given — no model is fitted."""
    return st.record_influence(name, url=url, replies=replies,
                               repliers=repliers)


def influence(st, limit=200):
    """Per-notable influence, the two layers split (ARMY-EVIDENCE C3).

    Only notables with observed engagement are listed. `command` is the hub
    layer (reply_count: the notable's own reach) and `amplify` is the outer
    layer (replier_count: the distinct amplifiers around it); they are counted
    separately because the cascade needs both a susceptible key majority and
    a hub whose readership retail still follows."""
    out = []
    for row in st.notables(limit=limit):
        rc = int(row.get("reply_count") or 0)
        rp = int(row.get("replier_count") or 0)
        if not (rc or rp):
            continue
        out.append({"name": row.get("name") or "",
                    "status": row.get("status") or "",
                    "command": rc, "amplify": rp,
                    "updated_at": float(row.get("updated_at") or 0)})
    out.sort(key=lambda r: -(r["command"] + r["amplify"]))
    return out


def is_confirmed(status):
    return (status or "") in CONFIRMED


SELF_CATEGORY = "self"


def is_self(st, name, url=""):
    """Is this author the operator's own account or managed Page?

    Matching goes through check()'s name/URL lookup — the same matching
    every other verdict uses — and requires the operator-curated
    category=self row. A stranger who merely shares a display name is
    only matched when the operator registered that exact name/URL as
    their own, with evidence.
    """
    _status, row = check(st, name, url)
    return bool(row) and str(row.get("category") or "").strip().lower() \
        == SELF_CATEGORY


def stale(st, days=STALE_DEFAULT_D):
    return st.notables(stale_d=days)


def summary(st):
    out = {}
    for row in st.notables(limit=10000):
        out[row["status"]] = out.get(row["status"], 0) + 1
    return out


def seed(st, path):
    return st.seed_notables(str(path))
