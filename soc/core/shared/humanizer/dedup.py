"""Duplicate-content guard: never reuse a near-identical comment (research
§3.3 boilerplate reuse, Graph API error 506, Meta like-farm duplicate comments).

Stores sent texts in sqlite; compares via Jaccard similarity of n-grams
(word 3-grams for latin text, char 4-grams for CJK).
"""

import re
import sqlite3
import time
import unicodedata

_CJK = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    if _CJK.search(text):
        return re.sub(r"[\s\W_]+", "", text, flags=re.UNICODE)
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def ngrams(norm: str):
    if not norm:
        return set()
    if " " not in norm and _CJK.search(norm):
        n = 4 if len(norm) >= 4 else max(len(norm), 1)
        return {norm[i:i + n] for i in range(max(len(norm) - n + 1, 1))}
    words = norm.split()
    if len(words) <= 2:
        return {" ".join(words)} if words else set()
    n = 3 if len(words) >= 3 else len(words)
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


class TextMemory:
    def __init__(self, db_path: str, identity: str, window: int = 50,
                 max_sim: float = 0.6):
        self.identity = identity
        self.window = window
        self.max_sim = max_sim
        self._db = sqlite3.connect(db_path)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS texts("
            "id INTEGER PRIMARY KEY, identity TEXT, text TEXT, "
            "norm TEXT, created_at REAL)")
        self._db.commit()

    def recent(self):
        cur = self._db.execute(
            "SELECT text, norm FROM texts WHERE identity=? "
            "ORDER BY id DESC LIMIT ?", (self.identity, self.window))
        return cur.fetchall()

    def best_match(self, text):
        norm = normalize(text)
        grams = ngrams(norm)
        best_sim, best_text = 0.0, None
        for stored, stored_norm in self.recent():
            sim = jaccard(grams, ngrams(stored_norm))
            if sim > best_sim:
                best_sim, best_text = sim, stored
        return best_sim, best_text

    def check(self, text):
        """Return (ok, sim, nearest_text). ok=False means too similar."""
        sim, near = self.best_match(text)
        return sim < self.max_sim, sim, near

    def record(self, text):
        self._db.execute(
            "INSERT INTO texts(identity, text, norm, created_at) VALUES (?,?,?,?)",
            (self.identity, text, normalize(text), time.time()))
        self._db.commit()

    def count(self):
        return self._db.execute(
            "SELECT COUNT(*) FROM texts WHERE identity=?",
            (self.identity,)).fetchone()[0]
