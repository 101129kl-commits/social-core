"""The text pipeline, in ONE place (it used to run inside each route CLI).

Every outgoing string goes clean -> validate -> gate -> near-duplicate
check before it may enter the queue: markdown residue, invisible
characters, AI discourse markers, AI-tell vocabulary, hashtag walls, links,
length against the ~90-char human mean, and "the same sentence twice"
(Graph 506 / the duplicate-comment signal). The gate blocks only on
severity=="error"; --force is the operator's escape hatch.

Sent texts are remembered per identity (TextMemory) — recording happens
when a send actually succeeds, so a dropped draft never pollutes the
memory and the same sentence may be retried after a fix.
"""

from dataclasses import dataclass, field

from .shared.humanizer import clean, gate as gate_blockers
from .shared.humanizer.dedup import TextMemory
from .shared.humanizer.validate import validate
from .util import trunc


@dataclass
class Prepared:
    text: str = ""
    issues: list = field(default_factory=list)
    blockers: list = field(default_factory=list)
    dup_sim: float = 0.0
    dup_near: str = ""
    force: bool = False

    @property
    def ok(self):
        return not self.blockers

    @property
    def reasons(self):
        return [f"{i['code']}: {i['detail']}" for i in self.blockers]


def memory(db_path, identity, window=50, max_sim=0.6):
    return TextMemory(str(db_path), identity, window=window,
                      max_sim=max_sim)


def prepare(text, *, db_path, identity, max_chars=200, force=False,
            memory_obj=None):
    """Run the pipeline. Returns Prepared (callers check .ok)."""
    cleaned = clean(text or "")
    issues = validate(cleaned, max_chars=max_chars)
    blockers = gate_blockers(issues)
    mem = memory_obj if memory_obj is not None else memory(db_path, identity)
    dup_ok, sim, near = (True, 0.0, "")
    if mem is not None:
        dup_ok, sim, near = mem.check(cleaned)
        if not dup_ok:
            blockers = list(blockers) + [{
                "code": "near-duplicate", "severity": "error",
                "detail": f"jaccard {sim:.2f} with a recent send "
                          f"({trunc(near, 60)!r}) — repeat yourself less"}]
    return Prepared(text=cleaned, issues=issues,
                    blockers=[] if force else blockers,
                    dup_sim=sim, dup_near=near, force=force)


def style_prompt(cfg, identity):
    """Optional voice prompt from the account's own history
    (state/style_<identity>.json, built by `facebook persona style`)."""
    path = cfg.paths.style_profile(identity)
    if not path.exists():
        return ""
    try:
        from .shared.humanizer import style_profile
        prof = style_profile.load(str(path))
        return style_profile.to_prompt(prof)
    except Exception:
        return ""
