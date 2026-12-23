"""Policy-lite rules ([[rule]] in config.toml) — the zero-code knobs.

The old project had a separate policy.toml DSL file; here the same idea
lives in the one config file as ordered rules. First rule whose atoms all
match wins and may short-circuit the gate, force a verdict, or require a
notification. Rule hits are recorded on the event/draft and shown in
`facebook trace` — a policy override is never silent.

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
  campaign_redline        our draft carries a red-line word from the declared
                          campaign (definition redlines + jurisdiction baseline)
  campaign_near_trade     the campaign ticker shows a reverse trade in its
                          journal on the same or next day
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
    # M0.2 ④: the write kind this draft would become (`comment`, `group_post`, or
    # a pack's own kind such as a PTT `push`). A platform's text limit is a
    # property of the *act*, not of the stranger's post — 42 Big5 bytes belongs
    # to a push, not to the article it answers — so an atom has to know which act
    # this is. "" means not decided yet, which is why a pack's limit table needs
    # a `default` key (soc/core/atoms.py).
    action_kind: str = ""


def sensitive_hits(words, event, draft_text):
    """Words are matched lowercased against both sides: the tell can be in
    what the stranger wrote (topic) or in what we are about to say."""
    if not words:
        return []
    hay = f"{(event or {}).get('text') or ''}\n{draft_text or ''}".lower()
    return sorted({w for w in words if w and w in hay})


def atom_hit(atom, ctx):
    """One atom from a `[[rule]] when` list, answered by the registry in
    soc/core/atoms.py rather than by ifs written here. Two things that used to be
    implicit inside this function are now stated once, where everyone can see
    them:

      one implementation per check. `status` and `doctor` list the atoms a rule
      may name, and they read the same table that answers, so the list can never
      turn into a second opinion — four lists that must agree is this repo's most
      productive source of bugs (M0.2 ②'s cap table, ③'s config-problem lists).
      And a pack's atoms become rule conditions for free: `ptt.big5_over_limit`
      is something a `[[rule]]` may name the moment the PTT pack exists, with no
      change at all to the rule engine.

      an unknown name raises instead of answering False. A rule naming a typo used
      to simply never fire, which in a system whose whole promise is that a policy
      override is never silent is the worst failure mode available: it reads as a
      policy that is applied. `atoms.problems()` reports that as a config problem
      now, so it surfaces before the first live evening instead of as an absence.
    """
    from . import atoms
    try:
        return atoms.check(atom, ctx)
    except atoms.AtomUnknown:
        raise ValueError(
            f"unknown rule atom {atom!r} — nothing in this deployment can "
            f"evaluate it. What may be named: "
            f"{', '.join(sorted(atoms.known_ids()))}. A rule naming an atom "
            f"nobody has never fires, which is not the same thing as a rule "
            f"that does not match.") from None
    except atoms.AtomError as e:
        raise ValueError(str(e)) from None


def evaluate(rules, ctx):
    """-> (rule_name, then_dict) for the first fully matching rule, else
    ("", {}) meaning "fall through to the built-in gate defaults".

    An atom that cannot answer *here* — this Python lacks the codec a platform's
    byte limit is written in, or an atom crashed on this particular text — does
    not let a rule cancel the operator's holds: it is recorded on `ctx.extra` and
    the rule counts as unmatched. Reading a check that never ran as a match would
    open a gate on the strength of a test that did not happen. The gate re-runs
    the atoms itself, and there the same fact becomes a hold a human is told
    about, which is the only place an unavailable check should ever end up.
    """
    for rule in rules or []:
        matched = True
        for a in rule.when:
            try:
                if not atom_hit(a, ctx):
                    matched = False
                    break
            except ValueError as e:
                msg = str(e)
                if "cannot evaluate" in msg or "raised" in msg:
                    ctx.extra.setdefault("atom_unavailable", []).append(
                        f"{a}: {msg}")
                    matched = False
                    break
                raise
        if matched:
            return rule.name or rule.when[0], dict(rule.then)
    return "", {}
