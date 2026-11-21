"""Policy-lite rules ([[rule]] in config.toml) — the zero-code knobs.

The old project had a separate policy.toml DSL file; here the same idea
lives in the one config file as ordered rules. First rule whose atoms all
match wins and may short-circuit the gate, force a verdict, or require a
notification. Rule hits are recorded on the event/draft and shown in
`fb2 trace` — a policy override is never silent.

Atoms (all cheap, deterministic facts about the situation):
  sensitive_word          word from data/sensitive_words.txt in event or draft
  author_notable          author is a verified notable / public person
  author_watch            author sits on the watch list (unverified)
  author_unknown          no notables entry for the author
  first_seen_author       we have never seen this author before
  draft_long              draft longer than [gate] max_auto_len
  container_risk_high     the container is flagged risk=high
  event_old               event older than the reply window
  read_budget_low         fewer than 25% of today's reads left
  text_contains:<片段>    substring in the event text
  author_contains:<片段>  substring in the author name
"""

from dataclasses import dataclass, field
from time import time


@dataclass
class Ctx:
    event: dict
    draft_text: str
    container: dict | None
    notable_status: str
    sensitive_hits: list
    first_seen_author: bool
    words: list
    read_budget_left: int = 10 ** 9
    reply_window_h: float = 48.0
    max_auto_len: int = 160
    extra: dict = field(default_factory=dict)


def sensitive_hits(words, event, draft_text):
    """Words are matched lowercased against both sides: the tell can be in
    what the stranger wrote (topic) or in what we are about to say."""
    if not words:
        return []
    hay = f"{(event or {}).get('text') or ''}\n{draft_text or ''}".lower()
    return sorted({w for w in words if w and w in hay})


def atom_hit(atom, ctx):
    name, _, arg = atom.partition(":")
    arg = arg.strip().lower()
    ev = ctx.event or {}
    if name == "sensitive_word":
        return bool(ctx.sensitive_hits)
    if name == "author_notable":
        return ctx.notable_status in ("notable", "public_person")
    if name == "author_watch":
        return ctx.notable_status == "watch"
    if name == "author_unknown":
        return ctx.notable_status in ("", "unknown")
    if name == "first_seen_author":
        return ctx.first_seen_author
    if name == "draft_long":
        return len(ctx.draft_text or "") > ctx.max_auto_len
    if name == "container_risk_high":
        return (ctx.container or {}).get("risk") == "high"
    if name == "event_old":
        ts = float(ev.get("ts") or 0)
        return bool(ts) and (time() - ts) > ctx.reply_window_h * 3600
    if name == "read_budget_low":
        return ctx.read_budget_left < 25
    if name == "text_contains":
        return bool(arg) and arg in str(ev.get("text") or "").lower()
    if name == "author_contains":
        return bool(arg) and arg in str(ev.get("author") or "").lower()
    raise ValueError(f"unknown rule atom {atom!r}")


def evaluate(rules, ctx):
    """-> (rule_name, then_dict) for the first fully matching rule, else
    ("", {}) meaning "fall through to the built-in gate defaults"."""
    for rule in rules or []:
        try:
            if all(atom_hit(a, ctx) for a in rule.when):
                return rule.name or rule.when[0], dict(rule.then)
        except ValueError:
            raise
    return "", {}
