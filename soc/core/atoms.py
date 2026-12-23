"""Gate atoms: who is allowed to say no, and what kind of no it is (M0.2 ④).

One word covered two very different things in the old shape of this code, so the
registry says them apart:

    hold   an operator's brake.  "I am nervous about this one; ask a human."
           A `[[rule]]` with `gate = "tier"` may cancel it — that is the whole
           point of rules, and facebook's semantics are unchanged.
    block  the platform's physics.  "the site will refuse this text as written."
           A rule cannot cancel it, because a rule is a preference and physics is
           not. A human can still force one send with a logged reason (or refuse
           even that, with `[gate] allow_block_override = false`).

`block` may only come from a **pack**. The core does not know any platform's hard
rules, and pretending otherwise is how a PTT board became `page/board` in M0.2
③ — a wrong answer delivered confidently is worse than a refusal, because the
refusal at least says what to do about it. So: facebook's built-in holds stay core and
stay `hold`; PTT's 42-Big5-byte push limit and a board's required `[類別]` prefix
are `block`, contributed by the pack that knows them.

The registry serves three masters on purpose, so the same fact is never stated
three times (this repo's recurring bug is exactly that — four lists that must
agree):

* `soc/core/rules.py` evaluates `[[rule]] when = [...]` through `check()` here,
  which also means a pack's atoms become usable as rule conditions for free;
* `soc/core/gate.py` runs `pack_findings()` — what the platform itself refuses —
  while its own built-in holds and their knobs stay where they are;
* `status.gate` and `doctor`'s `gate atoms` line read `described()` and
  `problems()`, so "which check exists, which one is switched off by a knob, and
  which rule references an atom nobody can evaluate" is visible without reading
  source. That last one matters more than it looks: a rule naming a typo'd atom
  never fires, which is a silent failure of the loudest kind in a system whose
  whole promise is that a policy override is never silent.

Pack atoms are namespaced (`ptt.big5_over_limit`), so a pack can never rename a
core check out of existence, and only the **active** pack's atoms are consulted —
two deployments in one process (the test harness does exactly this, and so does
`soc find/trace` forwarding in M3) must not mix two platforms' rules.
"""

import difflib
import math
import re
from time import time

from .providers.base import WRITE_PURPOSE

BLOCK_PREFIX = "block:"


class AtomError(Exception):
    """A registered atom is malformed or collides — the pack that shipped it
    cannot be loaded, rather than half-working."""


class AtomUnknown(KeyError):
    """A rule named an atom that nothing can evaluate (a typo, or an atom from a
    pack that is not the one this deployment runs)."""


class AtomUnavailable(Exception):
    """The atom could not answer right now (e.g. this Python lacks the codec the
    platform's byte limit is written in). Not a yes, not a no: the gate turns it
    into a *hold* with the reason spelled out, and `doctor` names it — a check
    that quietly stopped being able to run is the most dangerous kind of green."""


# ------------------------------------------------------------------ core atoms
# `check` is the single implementation of each test — `rules.atom_hit` used to
# inline the same ifs, and a second copy would have been a second opinion.
def _a_sensitive_word(ctx, arg=""):
    return bool(ctx.sensitive_hits)


def _a_author_notable(ctx, arg=""):
    return ctx.notable_status in ("notable", "public_person")


def _a_author_watch(ctx, arg=""):
    return ctx.notable_status == "watch"


def _a_author_unknown(ctx, arg=""):
    return ctx.notable_status in ("", "unknown")


def _a_first_seen_author(ctx, arg=""):
    return ctx.first_seen_author


def _a_draft_long(ctx, arg=""):
    return len(ctx.draft_text or "") > ctx.max_auto_len


def _a_container_risk_high(ctx, arg=""):
    return (ctx.container or {}).get("risk") == "high"


def _a_event_old(ctx, arg=""):
    ts = float((ctx.event or {}).get("ts") or 0)
    return bool(ts) and (time() - ts) > ctx.reply_window_h * 3600


def _a_read_budget_low(ctx, arg=""):
    # 25% of the day's reads left. The threshold is a constant here rather than a
    # knob, and it is reported that way: a dial that exists only in source is a
    # dial nobody can see, and `status` prints this number so an operator is not
    # left wondering why a rule stopped firing mid-day.
    return ctx.read_budget_left < 25


def _campaign_of(ctx):
    """The campaign facts `gate.build_ctx` resolved once for this evaluation
    (M7.4). `{}` when none were resolved — a deployment that declares no
    `[campaign]` gets the empty dict, and both campaign atoms are silent on
    it: the pack contract's old rule, silence is not somebody else's fact.
    A definition or journal that could not be read is not a silent pass
    either: `build_ctx` puts the named problem on `extra`'s
    `atom_unavailable`, and the gate reports it as "check could not run"."""
    extra = getattr(ctx, "extra", None) or {}
    camp = extra.get("campaign") if isinstance(extra, dict) else None
    return camp if isinstance(camp, dict) else {}


def _a_campaign_redline(ctx, arg=""):
    """M7.4: a red-line word from the declared campaign in our own draft —
    the definition's `redlines` plus the jurisdiction's statutory baseline
    (ARMY-EVIDENCE F6/C13). Resolved once by `build_ctx`; an atom never
    opens a file of its own."""
    return bool(_campaign_of(ctx).get("redline_hits"))


def _a_campaign_near_trade(ctx, arg=""):
    """M7.4: the campaign ticker shows a reverse trade in its trade journal
    on the same or next day (金永榮案 standard, ARMY-EVIDENCE F6) — the
    legal red line and the +0/+1 attribution window are the same fact."""
    return bool(_campaign_of(ctx).get("near_trade"))


def _a_text_contains(ctx, arg=""):
    return bool(arg) and arg in str((ctx.event or {}).get("text") or "").lower()


def _a_author_contains(ctx, arg=""):
    return bool(arg) and arg in str((ctx.event or {}).get("author") or "").lower()


CORE_ATOMS = (
    {"id": "sensitive_word", "check": _a_sensitive_word, "family": False,
     "why": "a word from data/sensitive_words.txt appears in the stranger's "
            "post or in our draft — the topic itself is the reason to ask",
     "knob": "gate.hold_sensitive_words"},
    {"id": "author_notable", "check": _a_author_notable, "family": False,
     "why": "the author is a confirmed notable or public person",
     "knob": "gate.hold_notable_author"},
    {"id": "author_watch", "check": _a_author_watch, "family": False,
     "why": "the author sits on the watch list (unverified)",
     "knob": "gate.hold_watch_author"},
    {"id": "author_unknown", "check": _a_author_unknown, "family": False,
     "why": "there is no notables entry for the author at all"},
    {"id": "first_seen_author", "check": _a_first_seen_author, "family": False,
     "why": "we have never seen this author before (do not auto-talk to a "
            "stranger on first contact)", "knob": "gate.hold_first_seen_author"},
    {"id": "draft_long", "check": _a_draft_long, "family": False,
     "why": "the draft is longer than [gate] max_auto_len — long AI essays are "
            "the bot tell", "knob": ""},
    {"id": "container_risk_high", "check": _a_container_risk_high,
     "family": False, "why": "the container is flagged risk=high",
     "knob": "gate.hold_container_risk"},
    {"id": "event_old", "check": _a_event_old, "family": False,
     "why": "the event is older than the reply window — replying now is its own "
            "tell"},
    {"id": "read_budget_low", "check": _a_read_budget_low, "family": False,
     "why": "fewer than 25% of today's reads are left; fetch volume is itself "
            "a detection signal"},
    {"id": "campaign_redline", "check": _a_campaign_redline, "family": False,
     "why": "our draft carries a red-line word from the declared campaign "
            "(the definition's own redlines plus its jurisdiction's statutory "
            "baseline) — silent when no [campaign] is declared", "knob": ""},
    {"id": "campaign_near_trade", "check": _a_campaign_near_trade,
     "family": False,
     "why": "the campaign ticker shows a reverse trade in its journal on the "
            "same or next day (金永榮案 standard) — silent when no [campaign] "
            "is declared", "knob": ""},
    {"id": "text_contains", "check": _a_text_contains, "family": True,
     "why": "`text_contains:<片段>` — a substring in the stranger's text"},
    {"id": "author_contains", "check": _a_author_contains, "family": True,
     "why": "`author_contains:<片段>` — a substring in the author name"},
)

_CORE_IDS = {a["id"] for a in CORE_ATOMS}

# ------------------------------------------------------------- the registry
_PACK_ATOMS = {}      # pack_id -> {atom_id -> atom dict}, replaced on (re)load
_FAMILIES = {a["id"] for a in CORE_ATOMS if a.get("family")}
_CHECKS = {a["id"]: a["check"] for a in CORE_ATOMS}


def _slug(value, what):
    s = str(value or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_]*", s):
        raise AtomError(f"{what} {value!r} must be lowercase letters, digits "
                        f"or _ (atom ids appear in `status`, in [[rule]] `when` "
                        f"lists and in audit lines, so they have to be "
                        f"copy-pasteable)")
    return s


def _validate_atom(pack_id, spec):
    if not isinstance(spec, dict):
        raise AtomError(f"pack {pack_id} atom {spec!r} is not a table")
    raw_id = str(spec.get("id") or "")
    if "." in raw_id:
        # checked before the general shape rule, because this failure deserves its
        # own sentence: the id is namespaced *by the registry*, so a dot in a pack's
        # own id would produce `ptt.a.b`, and nobody could tell which part was the
        # platform.
        raise AtomError(f"pack {pack_id} atom id {raw_id!r} must not contain a "
                        f"dot — the registry prefixes pack ids itself "
                        f"({pack_id}.{_slug(raw_id.replace('.', ''), 'atom id')}), "
                        f"which is what stops a pack from renaming a core check "
                        f"out of existence")
    aid = _slug(raw_id, "atom id")
    if aid in _CORE_IDS:
        raise AtomError(f"pack {pack_id} atom {aid!r} collides with a core "
                        f"atom of the same name; the pack's atoms are prefixed "
                        f"so this should not be possible, and if you meant to "
                        f"replace a core check, say so in the pack manifest "
                        f"instead of shadowing it")
    tier = str(spec.get("tier") or "block").strip().lower()
    if tier not in ("block", "hold"):
        raise AtomError(f"pack {pack_id} atom {aid!r} has tier {tier!r}; a "
                        f"pack atom is 'block' (the site will refuse this text "
                        f"as written) or 'hold' (ask a human). Nothing in the "
                        f"core gets to invent a third kind of no")
    check = spec.get("check")
    if not callable(check):
        raise AtomError(f"pack {pack_id} atom {aid!r} needs a callable check")
    why = str(spec.get("why") or "").strip()
    if not why:
        raise AtomError(f"pack {pack_id} atom {aid!r} needs a `why`: an atom "
                        f"whose reason nobody can read is a refusal an operator "
                        f"cannot act on")
    fix = spec.get("fix")
    if fix is not None and not callable(fix) and not isinstance(fix, str):
        raise AtomError(f"pack {pack_id} atom {aid!r}: fix must be a string or "
                        f"a callable taking the same ctx")
    return {"id": f"{pack_id}.{aid}", "short_id": aid, "pack": pack_id,
            "tier": tier, "why": why, "check": check, "fix": fix,
            "kind": str(spec.get("kind") or ""), "family": False}


def _size(text, spec):
    """Measured size in the unit the platform states its limit in, or None when
    the unit cannot be computed here (a missing codec)."""
    s = str(text or "")
    if spec.get("max_bytes") is not None:
        codec = str(spec.get("encoding") or "utf-8")
        try:
            return len(s.encode(codec))
        except (LookupError, UnicodeEncodeError):
            return None
    if spec.get("max_chars") is not None:
        return len(s)
    return None


def _base_kind(action_kind):
    """facebook's verbs speak `group_comment`/`page_post`; the platform's limit is a
    property of the *act* (a comment, a post, a push). Resolving through
    WRITE_PURPOSE is what keeps a pack from having to enumerate the core's verb
    spellings — and `default` in the pack's table covers whatever comes next."""
    k = str(action_kind or "").strip().lower()
    return WRITE_PURPOSE.get(k, k), k


def _limit_applies(key, action_kind):
    base, exact = _base_kind(action_kind)
    if key == "default":
        return True
    return key in (exact, base)


def _bytes_per_wide_char(codec):
    """How many bytes one Chinese character costs in this codec, computed from
    the codec itself rather than hardcoded — so the message a human reads says
    the truth for Big5 (2) and for UTF-8 (3) without anyone maintaining a
    table."""
    try:
        return len("中".encode(str(codec)))
    except (LookupError, UnicodeEncodeError):
        return 0


def _fix_for_limit(key, spec, ctx):
    base, exact = _base_kind(ctx.action_kind)
    kind_name = exact or base or key
    n = _size(ctx.draft_text, spec)
    if spec.get("max_bytes") is not None:
        codec = str(spec.get("encoding") or "utf-8")
        limit = int(spec["max_bytes"])
        over = max(int(n or 0) - limit, 0)
        wide = _bytes_per_wide_char(codec)
        extra = ""
        if wide and over:
            extra = (f" — that is about {math.ceil(over / wide)} Chinese "
                     f"characters in {codec}")
        return (f"{kind_name} text is {n} {codec} bytes and this platform stops "
                f"at {limit} for a {key}{extra}: trim at least {over} bytes")
    limit = int(spec["max_chars"])
    over = max(int(n or 0) - limit, 0)
    return (f"{kind_name} text is {n} characters and this platform stops at "
            f"{limit} for a {key}: trim at least {over} characters")


def _limit_atoms(pack_id, limits):
    """Turn a pack's declared `text_limits()` into block atoms.

    Limits are data, not code, because the thing they have to survive is being
    read: `status`, `doctor`, `config explain` and an agent's work order can all
    show a table, and none of them can show a closure. A platform whose rules are
    not expressible as a size limit (a board that requires a `[類別]` prefix, a
    login-count gate) declares its own atom beside this table.
    """
    out = []
    for raw_key, raw_spec in sorted((limits or {}).items()):
        key = _slug(raw_key, "text_limits key")
        spec = raw_spec if isinstance(raw_spec, dict) else {"max_chars": raw_spec}
        if spec.get("max_bytes") is None and spec.get("max_chars") is None:
            raise AtomError(f"pack {pack_id} text_limits[{key!r} needs "
                            f"max_chars or max_bytes — a limit that states no "
                            f"unit cannot be checked, and a limit nobody can "
                            f"read is a limit people trip over")
        if spec.get("max_bytes") is not None and int(spec["max_bytes"]) <= 0:
            raise AtomError(f"pack {pack_id} text_limits[{key!r}].max_bytes "
                            f"must be positive")
        codec = str(spec.get("encoding") or "utf-8")

        def fires(ctx, key=key, spec=spec):
            if not _limit_applies(key, ctx.action_kind):
                return False
            if _size(ctx.draft_text, spec) is None:
                raise AtomUnavailable(
                    f"the {key} limit is written in {codec} bytes, but this "
                    f"Python cannot encode with {codec!r} — the check cannot "
                    f"run, so a human has to decide rather than be told the "
                    f"text fits")

            return _size(ctx.draft_text, spec) > int(
                spec.get("max_bytes") if spec.get("max_bytes") is not None
                else spec["max_chars"])

        def fix(ctx, key=key, spec=spec):
            return _fix_for_limit(key, spec, ctx)

        unit = "bytes" if spec.get("max_bytes") is not None else "characters"
        cap = (spec.get("max_bytes") if unit == "bytes"
               else spec.get("max_chars"))
        out.append({
            "id": f"over_{key}_limit",
            "tier": "block",
            "kind": key,
            "why": (f"this platform refuses a {key} longer than {cap} {unit}"
                    + (f" (in {codec})" if unit == "bytes" else "")
                    + " — the site rejects it at submit time, so sending it is "
                      "a wasted attempt and a mark against the account"),
            "check": fires,
            "fix": fix,
        })
    return out


def register_pack(pack_id, manifest):
    """Load one pack's atoms (declared + the generated text-limit ones).
    Re-resolving a pack replaces its atoms, so `packs.reset()`-style reloading
    cannot accumulate stale rules."""
    pid = _slug(pack_id, "pack id")
    declared = []
    getter = getattr(manifest, "gate_atoms", None)
    if callable(getter):
        declared = list(getter() or [])
    limits = {}
    limits_getter = getattr(manifest, "text_limits", None)
    if callable(limits_getter):
        limits = dict(limits_getter() or {})
    specs = list(declared) + _limit_atoms(pid, limits)
    table = {}
    for spec in specs:
        atom = _validate_atom(pid, spec)
        if atom["id"] in table:
            raise AtomError(f"pack {pack_id} declares atom {atom['id']!r} "
                            f"twice (a generated text-limit atom and a declared "
                            f"one collide; rename the declared one)")
        table[atom["id"]] = atom
    _PACK_ATOMS[pid] = {"table": table, "limits": limits, "ids": tuple(sorted(table))}
    return table


def clear_pack(pack_id):
    _PACK_ATOMS.pop(str(pack_id or "").strip().lower(), None)


def active_pack_id():
    """The pack whose atoms are in force — and loading it is part of asking.

    A pack is bound when its config is loaded but only validated (its atoms
    registered) when it is resolved, and every surface that reads atoms —
    `pack_findings`, `described`, `limits_report`, `known_ids` — asks this
    question. If it only read the binding, a fresh deployment would report "this
    platform has no rules at all" until something else happened to resolve the
    pack, and 'no rules' is exactly the answer an operator misreads as safety
    (M0.2 ②'s cap table and ③'s config-problem lists are the same bug wearing
    different hats). So resolve here, and stay quiet on failure: a pack that
    cannot load is reported by `doctor`'s `platform pack` check, and the atom
    tables come out empty rather than raising inside a status print.
    """
    try:
        from . import packs
        pid = packs.active_id()
        if pid and pid not in _PACK_ATOMS:
            try:
                packs.active()               # resolve, which registers atoms
            except Exception:
                pass
        return pid
    except Exception:
        return ""


def reset():
    _PACK_ATOMS.clear()


# ---------------------------------------------------------------- evaluation
def known_ids():
    """Everything a `[[rule]] when` list may name right now: the core atoms
    (families by their bare name) plus the active pack's namespaced ids."""
    out = set(_CORE_IDS)
    entry = _PACK_ATOMS.get(active_pack_id()) or {}
    out |= set((entry.get("table") or {}))
    return out


def check(name_with_arg, ctx):
    """Evaluate one atom by name (`author_notable`, `text_contains:甜點`,
    `ptt.big5_over_limit`). Raises AtomUnknown rather than answering False: a
    rule naming a typo must not silently never fire."""
    name, _, arg = str(name_with_arg or "").partition(":")
    name = name.strip().lower()
    arg = arg.strip().lower()
    fn = _CHECKS.get(name)
    if fn is not None:
        return bool(fn(ctx, arg))
    entry = _PACK_ATOMS.get(active_pack_id()) or {}
    atom = (entry.get("table") or {}).get(name)
    if atom is None:
        raise AtomUnknown(name_with_arg)
    try:
        hit = atom["check"](ctx)
    except AtomUnavailable:
        raise
    except Exception as e:
        raise AtomError(f"atom {name_with_arg!r} raised {e!r} while looking at "
                        f"a draft — a pack atom that crashes must not be read "
                        f"as 'no', because that is how a platform rule goes "
                        f"away quietly") from e
    return bool(hit)


def pack_findings(ctx):
    """What the **active platform** has to say about this text:
    `(holds, blocks, unsure)`.

      holds   [(atom_id, why)]        the pack is nervous; ask a human
      blocks  [{"atom","why","fix"}]  the site will refuse it as written
      unsure  [str]                   an atom could not answer — which is a hold,
                                      never a green light

    Deliberately excludes the core's built-in holds: those live in gate.py, where
    the knobs and the wording operators read every day live (a first-seen author
    reason has exact wording and an exact knob, and the acceptance suite quotes
    it). This function answers the one question the core cannot: what does the
    platform itself refuse, and what should the human do about it. That is also
    why only the active pack runs — two deployments can share a process, and a
    PTT byte limit has no business judging a Facebook comment.
    """
    holds, blocks, unsure = [], [], []
    entry = _PACK_ATOMS.get(active_pack_id()) or {}
    for atom in sorted((entry.get("table") or {}).values(),
                       key=lambda a: a["id"]):
        try:
            if not atom["check"](ctx):
                continue
        except AtomUnavailable as e:
            unsure.append(f"{atom['id']}: {e}")
            continue
        except AtomError as e:
            unsure.append(str(e))
            continue
        except Exception as e:
            # a pack atom that raises — on one oddball text, or on every text
            # because somebody shipped a typo — is neither its rule firing nor its
            # rule passing. Reading a crash as "no" deletes a platform rule in
            # silence, which is the failure this step exists to prevent; reading it
            # as "yes" lets a typo in a pack block every send on that platform. The
            # way out of both mistakes is to say what happened: a human decides this
            # one, and the reason they are given is the crash.
            unsure.append(f"{atom['id']}: raised {e!r} while looking at this "
                          f"text, which is not the same as the rule matching "
                          f"(or not matching)")
            continue
        fix = atom.get("fix")
        try:
            fix_text = fix(ctx) if callable(fix) else (fix or atom["why"])
        except Exception as e:                    # a fix line must not take the
            fix_text = atom["why"]               # round down either
            unsure.append(f"{atom['id']}: could not compute the fix ({e})")
        if atom["tier"] == "block":
            blocks.append({"atom": atom["id"], "why": atom["why"],
                           "fix": str(fix_text or atom["why"])})
        else:
            holds.append((atom["id"], atom["why"]))
    return holds, blocks, unsure


def _knob_enabled(knob, ctx):
    """Has a knob switched this core hold off? Only `described()` asks, and it
    reads the answer through the ctx rather than a Config so an atom never needs
    the world: cfg travels in ctx.extra under "cfg". The gate itself keeps
    consulting its own knobs directly (see `pack_findings`) — one behaviour, two
    views of it, and the view that reports must never be the one that decides.
    """
    cfg = getattr(ctx, "extra", None) or {}
    cfg = cfg.get("cfg") if isinstance(cfg, dict) else None
    section, _, key = knob.partition(".")
    if cfg is None:
        return True
    table = getattr(cfg, section, None) or {}
    if not isinstance(table, dict):
        return True
    if section == "gate" and key == "hold_container_risk":
        return str(table.get(key, "high")).lower() == "high"
    return bool(table.get(key, True))


def described(cfg=None):
    """The visible list: id, what it checks, which kind of no it is, who owns it,
    and whether a knob has switched it off. Printed by `status` and `doctor`, so
    'which check is off today' is a question that can be answered without
    reading source or diffing config files."""
    out = []
    for atom in sorted(CORE_ATOMS, key=lambda a: a["id"]):
        knob = atom.get("knob") or ""
        enabled = True
        if knob and cfg is not None:
            class _Ctx:                        # the knobs live in ctx.extra.cfg
                pass

            ctx = _Ctx()
            ctx.extra = {"cfg": cfg}
            enabled = _knob_enabled(knob, ctx)
        out.append({"id": atom["id"], "tier": "hold", "owner": "core",
                    "why": atom["why"], "knob": knob, "enabled": enabled,
                    "family": bool(atom.get("family"))})
    pid = active_pack_id()
    entry = _PACK_ATOMS.get(pid) or {}
    for atom in sorted((entry.get("table") or {}).values(),
                       key=lambda a: a["id"]):
        out.append({"id": atom["id"], "tier": atom["tier"],
                    "owner": f"pack:{pid}", "why": atom["why"], "knob": "",
                    "enabled": True, "family": False,
                    "applies_to": atom.get("kind") or ""})
    return out


def limits_report():
    """The active pack's declared text limits, as data, for `status` and
    `doctor`: a limit that only exists inside a closure is a limit an operator
    trips over twice."""
    pid = active_pack_id()
    entry = _PACK_ATOMS.get(pid) or {}
    out = {}
    for key, spec in sorted((entry.get("limits") or {}).items()):
        spec = spec if isinstance(spec, dict) else {"max_chars": spec}
        codec = str(spec.get("encoding") or "utf-8")
        out[key] = {
            "max_bytes": spec.get("max_bytes"),
            "max_chars": spec.get("max_chars"),
            "encoding": codec if spec.get("max_bytes") is not None else "",
            "measurable_here": _size("中", spec) is not None,
            "bytes_per_chinese_char": (_bytes_per_wide_char(codec)
                                       if spec.get("max_bytes") is not None
                                       else 0),
        }
    return out


def problems(cfg):
    """(problems, warnings) — a registry the surfaces can trust.

    The one that actually bites: a `[[rule]]` naming an atom nothing can
    evaluate. Before this check, such a rule simply never fired, which in a
    system that promises "a policy override is never silent" is the loudest kind
    of silent failure there is.
    """
    bad, warns = [], []
    known = known_ids()
    for rule in getattr(cfg, "rules", None) or []:
        for atom in getattr(rule, "when", None) or []:
            name = str(atom or "").partition(":")[0].strip().lower()
            if not name:
                continue
            if name in known:
                continue
            near = difflib.get_close_matches(name, sorted(known), cutoff=0.6)
            bad.append(
                f"[[rule]] {getattr(rule, 'name', '') or rule.when!r} names "
                f"atom {atom!r} that nothing can evaluate"
                + (f" (did you mean {near[0]}?)" if near else "")
                + f" — the rule never fires, which is worse than an error: a "
                  f"policy nobody applies is a policy that reads as applied. "
                  f"Evaluatable atoms: {', '.join(sorted(known))}")
    for spec in limits_report().values():
        if spec.get("max_bytes") is not None and not spec["measurable_here"]:
            warns.append(
                f"a text limit is written in {spec['encoding']!r} bytes and "
                f"this Python cannot encode with that codec: the check will "
                f"hold for a human instead of blocking, so nothing gets sent "
                f"on the platform's authority — install a build with the codec "
                f"or state the limit in characters")
    return bad, warns
