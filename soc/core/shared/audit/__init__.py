"""Audit: JSONL action log + interval-variance verifier (acceptance: CV > 0.5)."""

import json
import math
import time


class AuditLog:
    def __init__(self, path, now_fn=time.time):
        self._path = path
        self._now_fn = now_fn

    def write(self, event):
        event = dict(event)
        event.setdefault("ts", self._now_fn())
        with open(self._path, "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")

    def read(self, event=None):
        out = []
        try:
            with open(self._path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    rec = json.loads(line)
                    if event is None or rec.get("event") == event:
                        out.append(rec)
        except FileNotFoundError:
            pass
        return out


def intervals_cv(path):
    """Coefficient of variation of gaps between consecutive done events.
    Returns None when fewer than 2 done actions exist."""
    ts = sorted(r["ts"] for r in AuditLog(path).read("done"))
    if len(ts) < 2:
        return None
    gaps = [b - a for a, b in zip(ts, ts[1:])]
    mean = sum(gaps) / len(gaps)
    if mean <= 0:
        return None
    var = sum((g - mean) ** 2 for g in gaps) / len(gaps)
    return math.sqrt(var) / mean
