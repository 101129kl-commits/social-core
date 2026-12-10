"""Which platform this process is talking to, and what it is allowed to ask it.

M0.2 ③ introduced this module. Before it, the engine hard-coded one platform's
vocabulary in three places (`containers.py`, the guard in `writers.py`, the
derived kind in `state.py`), so a second platform was not "a new pack" — it was
an edit to the engine, and the engine's answers came back wrong in silence
(a PTT board named `page/board`, every board collapsed onto one container). See
`soc/platforms/facebook/containers.py` for that damage in concrete keys.

The contract, in the direction the engine is allowed to ask:

    REQUIRED  id                          str, must equal the registry key
              display_name                str, for humans (status, doctor)
              container_key(raw)          -> str    (idempotent, "" for "")
              container_prefixes()        -> tuple of non-empty str
              classify_container(key)     -> {"kind": str, "addressable": bool}
    OPTIONAL  permalink_ids(url)          -> (post_id, comment_id), ("","")
                                                    when the platform's own
                                                    ingest already has the ids
              container_samples()         -> tuple of (raw, expected_key) the
                                             pack is willing to be tested on

Anything else a pack owns (its providers, verbs, gate atoms, text limits, pace
classes, presentation) arrives in later milestones; this file only pins the
vocabulary the engine already needs, because that vocabulary was the part the
engine was quietly inventing on the platform's behalf.

Two laws are checked when a pack is loaded, not on the first live action:
`container_key("") == ""` (the guard depends on being able to say "nothing"
without inventing a container) and `classify_container("")["addressable"]` is
False (a key the pack did not shape is refused, never guessed at). A pack that
ships `container_samples` additionally gets the idempotence law run over them;
one that doesn't gets named out loud in `doctor` instead of being assumed fine.

No silent fallback: an unknown platform id, a manifest with a missing method, or
a manifest that calls itself something other than its registry key is a
`PackError`, which becomes a red `doctor` line. Substituting "the platform that
happened to work" is how a deployment ends up writing to the wrong site.

Process binding: one identity = one login = one queue = one platform, so the id
is bound once per config load (`bind`, called from `config.load`) and lookups
after that are dictionary reads. That matters for tempo, not just tidiness: the
entry-point scan costs 70-88 ms on this machine and the hot path runs `facebook step
/ answer / ok` as separate processes — the same cost that once dragged
`gap_audit_cv` from 1.2 to 0.27 (see docs/PROTOCOL.md §7 and
docs/KNOWN-FLAKINESS.md).
"""

import importlib
import os

GROUP = "soc.platforms"

# Built-ins, spelled as import specs so nothing here imports a platform module
# at import time (a pack that needs playwright must stay importable without it).
BUILTIN = {
    "facebook": "soc.platforms.facebook:Pack",
    "fake": "soc.platforms.fake:Pack",
}

# What a deployment talks to when its config says nothing. The legacy default,
# recorded here and reported by `status` as source="default": facebook v2 spoke
# Facebook and every existing state DB holds Facebook-shaped keys.
DEFAULT_ID = "facebook"

REQUIRED_STRS = ("id", "display_name")
REQUIRED_CALLABLES = ("container_key", "container_prefixes",
                      "classify_container")
OPTIONAL_CALLABLES = ("permalink_ids", "container_samples",
                      # M0.2 ④: a platform's hard rules. `text_limits` is a table
                      # (limits are data: `status`, `doctor` and an agent's work
                      # order can all show a table, none of them can show a
                      # closure); `gate_atoms` is for the rules that are not a
                      # size limit — a board that requires a [類別] prefix, a
                      # login-count gate — declared as checks the pack owns.
                      "text_limits", "gate_atoms",
                      # M0.2 ⑥: the pack's own dials. A platform has settings the
                      # core cannot invent (a push gap, a required prefix), and a
                      # pack that had to put them in `[limits]` would be asking
                      # the core to host one platform's vocabulary again — ③'s
                      # whole argument, one layer up.
                      "knobs",
                      "pace_class",
                      # M1-c: which names may appear as `[read]`/`[write]` keys.
                      # The core's own purpose list is the vocabulary it grew up
                      # with (Facebook's), and a PTT deployment could not bind a
                      # writer for a push until the pack got a say — see the
                      # purpose law in soc/core/config.py.
                       "bind_names",
                       # M2: the questions a pack wants the operator's `doctor` to
                       # ask about its own platform. Before this hook the core
                       # answered them itself - it imported one platform's provider
                       # module and printed a `browser selectors` row for every
                       # deployment, so (measured) a PTT deployment was shown
                       # Facebook's Playwright selectors and told they were fine.
                       # A check that reads true about a machine that has nothing to
                       # do with the deployment in front of the operator is worse
                       # than no check: it is a green light nobody earned.)
                       "doctor_checks",
                       # M2: the words this platform uses when a sentence about
                       # a post has to name the thing it sits in. The persona
                       # prompt is assembled in the core, and it has to say
                       # something where a container is unknown - until now it
                       # said Facebook's, so (measured) a PTT deployment was told
                       # its article came from a "粉絲團/社團". A pack that stays
                       # silent gets generic words, not the default platform's.)
                       "nouns",
                       # M2: verbs a pack runs itself. `login` and `x-probe`
                       # drive whatever interaction this platform offers a
                       # human, so the pack has to own them: the core used to
                       # import one platform's provider module to run them, and
                       # (measured) a PTT deployment running `facebook login` opened a
                       # Chromium window and logged into Facebook.)
                       "tool_verbs",
                       # The merge's A/C account modes are a Facebook fact, not
                       # a core fact: the scraper owns a separate read profile
                       # (A) or shares the core's browser (C). A pack that has
                       # no scraper declares nothing, and `doctor` / `mode`
                       # stop asking its operator about a choice that does not
                       # exist on that platform.
                       "account_modes",
                       # The merge's mode C (MERGE-PLAN §4.3): the read loop is
                       # one platform's crawler, so the phase that runs it is
                       # the pack's. The alternative was measured, not feared:
                       # wiring `collect` into the round first grew
                       # `from soc.platforms.facebook.read.scraper...` inside
                       # `soc/core/step.py`, which is ③'s argument one phase
                       # later — a second platform with its own crawler would
                       # then need an edit to the engine, not a manifest. Paid
                       # by this hook: the core asks, the pack runs its loop on
                       # the browser the core owns, and a pack with no crawler
                       # simply does not answer.
                       "collect_phase",
                       # The merge's inventory read: the account's own groups
                       # and Pages are a platform fact (where the lists are,
                       # what their links look like), so the verb asks the pack
                       # and the pack answers. A pack with no browser says
                       # nothing, and `scope discover` says that out loud.
                       "discover_containers")


OPTIONAL_STRS = ("voice",)      # which output accent the pack speaks (⑤)


def bind_names(platform_id):
    """The `[read]`/`[write]` key names a platform's own pack allows.

    The core's defaults are the vocabulary it grew up with — Facebook's
    `page_comment`, `group_post`, `react`. Before M1-c the purpose law checked
    against that list and nothing else, so `[write] push = "ptt"` was refused as
    an unknown purpose while the config loaded: a PTT deployment could not bind a
    writer for a push at all, which made PTT publishing impossible by law rather
    than by omission, and nobody said so out loud (the answer was a ValueError at
    load, not a diagnostic). The names a platform may bind now come from that
    platform's pack — ③'s containers, ④'s hard rules, ⑥'s dials, and the write
    vocabulary, again.

    A pack that says nothing contributes nothing, so a mistyped `[platform] id`
    still cannot make a bad key legal: the law stops being one platform's
    vocabulary without becoming permission. Garbage from a pack shows up as an
    unknown-purpose refusal at the door, which is the loud direction.
    """
    try:
        manifest = resolve(str(platform_id or "").strip().lower())
    except Exception:
        return {}
    hook = getattr(manifest, "bind_names", None)
    if not callable(hook):
        return {}
    table = hook() or {}
    if not isinstance(table, dict):
        return {}
    out = {}
    for sect in ("read", "write"):
        got = table.get(sect)
        if got:
            out[sect] = {str(v).strip().lower() for v in got}
    return out


class PackError(Exception):
    """A pack cannot serve this deployment: unknown id, broken manifest, or a
    manifest that disagrees with its own registry key."""


# ------------------------------------------------------------------ registry
_DYNAMIC = {}        # id -> object or "module:attr" spec, for tests and any
                     # pack loaded without an install step (the tests use the
                     # same door)
_KNOWN = None        # id -> spec, entry-point scan once per process (see the
                     # module docstring: the scan is what used to eat the gaps)
_ORIGIN = {}         # id -> "built-in" | "entry-point" | "in-process", so
                     # `doctor` can say where the pack a deployment is using
                     # actually came from instead of implying it is ours
_RESOLVED = {}       # id -> validated manifest
_BOUND = {"id": DEFAULT_ID, "source": "default"}
_LAW_NOTE = {}       # id -> what the load-time law check found, for doctor
_KNOBS = {}          # id -> {section: {key: entry}}, validated at load (⑥)
_BOUND_CFG = None    # the Config this process bound to, so a pack's written
#                     values can be read without every pack reaching for cfg
#                     itself (one place to type, default and complain about them)


def _atom_clear(pid):
    """Atoms are derived from a resolved pack, so dropping a pack must drop its
    checks — a stale platform rule would otherwise keep refusing text for a site
    this deployment no longer talks to."""
    try:
        from . import atoms
        atoms.clear_pack(pid)
    except Exception:
        pass


def _knob_clear(pid):
    """Same rule as `_atom_clear`, for dials: a pack that is gone must not keep
    a section that `status`, `explain` and the consent snapshot still advertise."""
    _KNOBS.pop(str(pid or ""), None)


def _atom_reset():
    try:
        from . import atoms
        atoms.reset()
    except Exception:
        pass


def _import_spec(spec):
    mod_name, _, attr = str(spec).partition(":")
    try:
        obj = importlib.import_module(mod_name)
    except ImportError as e:
        raise PackError(f"pack module {mod_name!r} cannot be imported: {e}") \
            from e
    if not attr:
        return obj
    try:
        return getattr(obj, attr)
    except AttributeError:
        raise PackError(
            f"pack spec {spec!r} has no {attr!r}: the registry points at a "
            f"manifest that is not there (a pack module must define {attr}, "
            f"or the spec must name no attribute)") from None


def register(pack_id, manifest, replace=False):
    """Add a pack in-process: tests, and a future dynamic-pack loader that does
    not want to require `pip install`. `known()` lists it, so `doctor`,
    `config set platform id` and `status` all see it like an installed one."""
    pid = str(pack_id or "").strip().lower()
    if not pid:
        raise PackError("register needs a platform id")
    if pid in _DYNAMIC and not replace:
        raise PackError(f"platform {pid!r} is already registered in-process; "
                        f"pass replace=True to replace it")
    _DYNAMIC[pid] = manifest
    _ORIGIN[pid] = "in-process"
    _RESOLVED.pop(pid, None)
    _LAW_NOTE.pop(pid, None)
    _atom_clear(pid)
    _knob_clear(pid)
    return pid


def unregister(pack_id):
    pid = str(pack_id or "").strip().lower()
    _DYNAMIC.pop(pid, None)
    _RESOLVED.pop(pid, None)
    _LAW_NOTE.pop(pid, None)
    _atom_clear(pid)
    _knob_clear(pid)
    return pid


def known():
    """id -> import spec, from the entry-point group plus the built-in table.
    Cached: the scan reads every installed distribution's metadata (70-88 ms
    here) and the pacer's tempo cannot afford that per action. `origin()` says
    where an id came from, which is what makes "a third-party pack just replaced
    the built-in one" a visible fact instead of a guess."""
    global _KNOWN
    if _KNOWN is None:
        found, origin = dict(BUILTIN), {}
        for pid in BUILTIN:
            origin[pid] = "built-in"
        try:
            from importlib.metadata import entry_points
            eps = entry_points()
            group = (eps.select(group=GROUP) if hasattr(eps, "select")
                     else eps.get(GROUP, []))
            for ep in group or ():
                # an installed pack overrides a built-in only when it is NOT the
                # built-in itself: a plain editable install of this repo
                # republishes the same spec, and doctor must not then claim a
                # third party replaced Facebook with an identical copy
                spec = f"{ep.module}:{ep.attr}" if ep.attr else ep.module
                if found.get(ep.name) != spec:
                    found[ep.name] = spec
                    origin[ep.name] = "entry-point"
                elif ep.name not in origin:
                    found[ep.name] = spec
                    origin[ep.name] = "entry-point"
        except Exception:               # nothing installed: the suite runs
            pass                        # with no install at all, by design
        _KNOWN = found
        _ORIGIN.update(origin)
    out = dict(_KNOWN)
    for pid in _DYNAMIC:
        out[pid] = _DYNAMIC[pid]
        _ORIGIN[pid] = "in-process"
    return out


def origin(pack_id):
    return _ORIGIN.get(str(pack_id or "").strip().lower(), "")


def reset():
    """Forget every cache. Tests use it; so does `--platform` style tooling
    that needs a clean view after changing the table."""
    global _KNOWN, _RESOLVED, _LAW_NOTE, _BOUND_CFG
    _KNOWN, _RESOLVED, _LAW_NOTE = None, {}, {}
    _DYNAMIC.clear()
    _ORIGIN.clear()
    _atom_reset()
    _KNOBS.clear()
    _BOUND_CFG = None
    for pid in BUILTIN:
        _ORIGIN[pid] = "built-in"
    _BOUND["id"], _BOUND["source"] = DEFAULT_ID, "default"


# --------------------------------------------------------------------- bind
def bind(cfg=None, source="config"):
    """Say which platform this process talks to. `config.load` calls it, so a
    deployment's `[platform] id` (or $SOC_PLATFORM) is the last word, and the
    binding follows the config that was actually loaded instead of whatever a
    previous command left behind in the same process.

    $SOC_PLATFORM wins over the file on purpose: the cross-platform `soc`
    forwarder (M3) and the conformance suite both need to point one checkout at
    another platform without editing a deployment's config. Where the value came
    from is reported by `status`, so nothing here is invisible.
    """
    env = str(os.environ.get("SOC_PLATFORM") or "").strip()
    global _BOUND_CFG
    if cfg is not None:
        # ⑥: a pack's written values are read from the config that was actually
        # loaded (see `knob_values`). Binding must not leave a previous
        # deployment's config behind, which in a test process or a future `soc
        # status-all` means two platforms in one interpreter.
        _BOUND_CFG = cfg
    pid, src = "", ""
    if env:
        pid, src = env, "$SOC_PLATFORM"
    else:
        # `config load` already worked out whether the file said something or
        # the built-in default filled in, and records it as platform_source —
        # which is the difference between "this deployment chose Facebook" and
        # "nobody said anything". Reconstructing that here from the value alone
        # would have made every bare install claim it was configured.
        pid = str(getattr(cfg, "platform", "") or "").strip()
        if pid:
            src = str(getattr(cfg, "platform_source", "") or "") or "config"
        elif cfg is not None:
            raw = (getattr(cfg, "raw", None) or {}).get("platform") or {}
            pid = str((raw or {}).get("id") or "").strip()
            if pid:
                src = "config"
    if not pid:
        _BOUND["id"], _BOUND["source"] = DEFAULT_ID, "default"
        return DEFAULT_ID
    _BOUND["id"] = pid.lower()
    _BOUND["source"] = src or source
    return _BOUND["id"]


def active_id():
    return _BOUND["id"]


def active_source():
    return _BOUND["source"]


def active():
    """The bound pack, validated. Raises PackError rather than answering with
    whichever platform happened to work."""
    return resolve(active_id())


def resolve(pack_id):
    pid = str(pack_id or DEFAULT_ID).strip().lower()
    if pid in _RESOLVED:
        return _RESOLVED[pid]
    table = known()
    if pid not in table:
        raise PackError(
            f"unknown platform {pid!r}. known platforms: "
            f"{', '.join(sorted(table)) or '(none)'} — a platform is selected "
            f"by `[platform] id`, and a typo must stop the deployment instead "
            f"of falling back to a different site")
    manifest = _import_spec(table[pid]) if isinstance(table[pid], str) \
        else table[pid]
    if isinstance(table[pid], str):
        _check_shadowed_hooks(pid, table[pid], manifest)
    _validate(pid, manifest)
    _RESOLVED[pid] = manifest
    return manifest


def _check_shadowed_hooks(pid, spec, m):
    """A capability the manifest does not expose does not exist — say so at load.

    A `module:Class` spec makes this easy to get wrong: the module can define
    `text_limits()` a few lines under the class, everything imports, `getattr`
    answers "absent", and the pack ships fewer abilities than its own file claims.
    That is how ④'s text limits ended up **written but never read** in both built-in
    packs — the engine asked the manifest, the manifest never had them, and every
    test stayed green because each one registered its own fixture pack rather than
    asking whether the shipped pack's contribution was wired at all. Only somebody
    comparing the file against doctor's line would have noticed, and a fact nobody
    is required to compare is a fact that drifts.
    """
    mod_name = str(spec).partition(":")[0].strip()
    if not mod_name:
        return                          # the manifest *is* the module
    try:
        mod = importlib.import_module(mod_name)
    except ImportError:
        return                          # `_import_spec` already reported that
    if getattr(m, "__module__", "") != mod.__name__:
        return                          # the class lives elsewhere; nothing to say
    hidden = [name for name in tuple(OPTIONAL_CALLABLES) + tuple(OPTIONAL_STRS)
              if name not in set(dir(m)) and callable(getattr(mod, name, None))]
    if hidden:
        raise PackError(
            f"pack {pid!r} defines {', '.join(sorted(hidden))}() in {mod_name}, "
            f"but its manifest ({spec}) does not expose them: the engine asks the "
            f"manifest, so an ability written beside it is an ability this "
            f"deployment does not have. Either make {', '.join(sorted(hidden))} "
            f"a @staticmethod on the manifest class, or delete it and stop "
            f"documenting a rule that nothing reads")


def _validate(pid, m):
    """Manifest shape, checked at load. Every failure names the thing that is
    missing, because the reader is usually looking at a third-party pack."""
    for attr in REQUIRED_STRS:
        val = getattr(m, attr, "")
        if not isinstance(val, str) or not val.strip():
            raise PackError(f"pack {pid!r} must define a non-empty str {attr}")
    if str(m.id).strip().lower() != pid:
        raise PackError(
            f"pack {pid!r} calls itself {m.id!r}: the registry key and the "
            f"manifest's own id have to agree, or `status` and `--platform` "
            f"will disagree about which site you are on")
    for attr in REQUIRED_CALLABLES:
        if not callable(getattr(m, attr, None)):
            raise PackError(
                f"pack {pid!r} must provide {attr}() — it is how the engine "
                f"learns this platform's container vocabulary; the engine has "
                f"no vocabulary of its own")
    for attr in OPTIONAL_CALLABLES:
        val = getattr(m, attr, None)
        if val is not None and not callable(val):
            raise PackError(f"pack {pid!r}: {attr} must be callable or absent")
    for attr in OPTIONAL_STRS:
        val = getattr(m, attr, None)
        if val is not None and not isinstance(val, str):
            raise PackError(f"pack {pid!r}: {attr} must be a string or absent")
    # M0.2 ⑤: a pack is allowed to say which output accent it speaks, and it is
    # allowed to name only a voice that exists. Checked here, at load, rather
    # than at print time: the alternative is a deployment that works all day and
    # then fails the first time somebody asks it for JSON, which is the worst
    # possible moment to discover a typo. And the core may not guess the accent
    # on a pack's behalf either — the number an agent branches on is part of the
    # platform's contract, and only the platform gets to say what it is.
    want = getattr(m, "voice", None)
    if want is not None:
        from . import dialect              # late on purpose: `dialect` imports
                                           # `packs` at module level
        want = str(want).strip().lower()
        if want not in dialect.known():
            raise PackError(
                f"pack declares voice {getattr(m, 'voice', None)!r}, which this "
                f"build does not define (pack {pid!r}). voices: "
                f"{', '.join(dialect.known())} — a pack that invents a voice "
                f"invents an exit code nobody agreed to")
        m.voice = want

    # the two laws, run now so the answer cannot be "it broke on the third
    # `scope add` of the first live evening"
    try:
        empty_key = m.container_key("")
        empty_class = m.classify_container("")
        prefixes = tuple(m.container_prefixes())
    except Exception as e:
        raise PackError(f"pack {pid!r} raised while answering the load-time "
                        f"container questions: {e}") from e
    if str(empty_key or "") != "":
        raise PackError(f"pack {pid!r}.container_key('') returned "
                        f"{empty_key!r}: an empty target must stay empty, or "
                        f"the guard invents a container for a target it cannot "
                        f"see and sends to the wrong place")
    if not isinstance(empty_class, dict) or \
            bool(empty_class.get("addressable")):
        raise PackError(f"pack {pid!r}.classify_container('') must say "
                        f"addressable=False: a key the pack did not shape is "
                        f"refused, never guessed at")
    if not prefixes or any(not str(p) for p in prefixes):
        raise PackError(f"pack {pid!r}.container_prefixes() must return "
                        f"non-empty prefixes — they are how the guard knows a "
                        f"key has already been normalised")
    probe = f"{prefixes[0]}probe"
    got = m.container_key(probe)
    if str(got) != probe:
        raise PackError(f"pack {pid!r}.container_key() is not idempotent: "
                        f"{probe!r} became {got!r}. The guard and the work "
                        f"orders hand each other keys on every pass, so a "
                        f"function that re-mangles its own output drifts the "
                        f"scope table by itself")
    if callable(getattr(m, "container_samples", None)):
        bad = []
        for raw, want in m.container_samples() or ():
            got = str(m.container_key(raw) or "")
            if got != str(want):
                bad.append(f"{raw!r}->{got or '(none)'}!={want!r}")
            elif str(m.container_key(got)) != got:
                bad.append(f"{got!r} is not its own fixed point")
        if bad:
            raise PackError(f"pack {pid!r} fails its own container law: "
                            + "; ".join(bad[:4]))
        _LAW_NOTE[pid] = "container law verified on %d samples" % \
            len(m.container_samples() or ())
    else:
        _LAW_NOTE[pid] = ("pack ships no container_samples(), so the "
                          "idempotence law is checked only on the probe key")
    # M0.2 ④: the pack's atoms are registered as part of loading, so a pack with
    # a malformed check cannot be used at all — a platform rule that fails to
    # load must not read as a platform rule that was satisfied.
    try:
        from . import atoms
        atoms.clear_pack(pid)
        atoms.register_pack(pid, m)
    except Exception as e:
        raise PackError(f"pack {pid!r} ships gate atoms that cannot be loaded: "
                        f"{e}") from e
    # M0.2 ⑥: the same rule for dials. A knob table that is wrong is refused when
    # the pack loads, because the alternative is a `[ptt]` line in somebody's
    # config that does nothing, reported by nobody.
    _knob_clear(pid)
    _knob_law(pid, m)
    return m


# ------------------------------------------------------------------- knobs
def _knob_law(pid, m):
    """Check a pack's knob table at load, and cache it.

    The law is short and each clause exists because of a failure mode this repo
    has already met:

    * **the section must be the pack's own id** — the isolation guarantee. A pack
      that could write into `[limits]` could move another platform's send cap, and
      two packs that both claimed `[top] min_gap_s` would leave `config explain`
      holding one of them with no way to say which;
    * **no dots in a key** — `key_path` is `section.key`, and a dotted key would
      make `explain ptt.push.min_gap_s` ambiguous rather than wrong;
    * **the type must be one the registry knows, and the default must satisfy
      its own type** — a default that fails its type is a knob whose *shipped*
      value would be reported as a config problem in every fresh deployment, which
      is ④'s "a limit that can never fire is noise" applied the other way;
    * **the reader string must name a path inside this pack's own tree** — so
      `config explain` cannot be made to point at a core module the pack does not
      own, which is how a documented knob becomes a lie about where to read it.
    """
    raw = None
    getter = getattr(m, "knobs", None)
    if getter is None:
        _KNOBS[pid] = {}
        return
    try:
        raw = getter()
    except Exception as e:
        raise PackError(f"pack {pid!r}.knobs() raised: {e}") from e
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise PackError(f"pack {pid!r}.knobs() must return "
                        f"{{section: {{key: entry}}}}, got {type(raw).__name__}")
    from . import knobs as _kn             # late: `knobs` imports this module
    bad = []
    table = {}
    for sect, row in (raw or {}).items():
        sect = str(sect or "").strip().lower()
        if sect != pid:
            bad.append(f"section {sect!r}: a pack's knobs live in a section named "
                       f"after the pack itself ({pid!r}), so no platform can put a "
                       f"dial inside another's or inside the core's")
            continue
        if not isinstance(row, dict):
            bad.append(f"[{sect}] must be a table of key = entry")
            continue
        out = {}
        for key, entry in row.items():
            key = str(key or "").strip()
            if not key or "." in key:
                bad.append(f"[{sect}] key {key!r}: keys are one word, because "
                           f"`config explain` spells a knob as {pid}.<key>")
                continue
            if not isinstance(entry, dict):
                bad.append(f"[{sect}] {key}: entry must be a dict built by "
                           f"`knobs.pack_knob(...)`")
                continue
            why = str(entry.get("why") or "").strip()
            if not why:
                bad.append(f"[{sect}] {key}: no explanation, so `config explain` "
                           f"would show a dial nobody can reason about")
            want = entry.get("type")
            if want not in _kn.TYPES:
                bad.append(f"[{sect}] {key}: type {want!r} is not one the registry "
                           f"knows ({', '.join(sorted(_kn.TYPES))})")
                continue
            src = str(entry.get("pack_source") or entry.get("readers") or "").strip()
            if not src.startswith(f"soc/platforms/{pid}/"):
                bad.append(f"[{sect}] {key}: reads {src!r}, which is outside this "
                           f"pack's own tree (soc/platforms/{pid}/...) — "
                           f"`config explain` points a reader at the code that "
                           f"actually obeys the dial, so it has to be true")
            default = entry.get("default")
            if default is None:
                bad.append(f"[{sect}] {key}: declares no default. A pack must say "
                           f"what its own dial is when nobody writes it — the core "
                           f"cannot know what this platform's gap or prefix rule "
                           f"should be, and a value it invented is one nobody "
                           f"agreed to (write \"\" or 0 if that is the answer)")
            problem = _kn.value_problem(want, default, entry)
            if problem:
                bad.append(f"[{sect}] {key}: its own default {default!r} "
                           f"{problem} — a shipped default that fails its type "
                           f"would make every fresh deployment report a config "
                           f"problem it did not cause")
            choices = entry.get("choices")
            if choices and default not in list(choices):
                bad.append(f"[{sect}] {key}: default {default!r} is not one of the "
                           f"choices this knob lists ({', '.join(map(str, choices))})")
            out[key] = entry
        table[sect] = out
    if bad:
        raise PackError(f"pack {pid!r} ships knobs that cannot be used: "
                        + "; ".join(bad[:5])
                        + (f" (+{len(bad) - 5} more)" if len(bad) > 5 else ""))
    _KNOBS[pid] = table


def knob_table(pack_id=None):
    """`{section: {key: entry}}` a pack contributes ({} when it ships none).

    Resolving the pack is what validates the table, so this is the door every
    reader uses — `allowed()`, `explain`, `config show`, `consent.snapshot()` and
    `doctor` all end up here, which is the point: one table, and a pack cannot be
    half-installed with half a knob registry.
    """
    pid = str(pack_id or active_id() or "").strip().lower()
    if not pid:
        return {}
    if pid not in _KNOBS:
        resolve(pid)                      # validates and fills _KNOBS[pid]
    return _KNOBS.get(pid) or {}


def knob_values(pack_id=None, cfg=None):
    """Typed effective values for one pack's knobs: its defaults, with whatever
    the deployment wrote on top.

    One function rather than letting each pack read `cfg.raw` itself, because the
    pack would then see a TOML type while `config explain` showed the registry's
    type, defaults would be repeated in two places, and a bad written value would
    fail somewhere inside the platform instead of being named. A value that fails
    its type falls back to the pack's default and is *reported* — same rule ④
    wrote for a check that cannot run: not being able to read a dial is never a
    licence to pretend the interesting one is off.
    """
    from . import knobs as _kn
    pid = str(pack_id or active_id() or "").strip().lower()
    cfg = cfg if cfg is not None else _BOUND_CFG
    out, problems, warnings = {}, [], []
    for sect, row in (knob_table(pid) or {}).items():
        written = {}
        if cfg is not None:
            written = dict(((getattr(cfg, "raw", None) or {}).get(sect)) or {})
        for key, entry in row.items():
            want, default = entry.get("type"), entry.get("default")
            if key in written:
                raw = written[key]
                problem = _kn.value_problem(want, raw, entry)
                if problem:
                    problems.append(f"[{sect}] {key} {problem}")
                    out[key] = default
                else:
                    # the value as written. TOML already gives the right Python
                    # type for every knob the law allows, and a hand-written
                    # `min_push_gap_s = "45"` was refused above with a message that
                    # says so — quietly parsing it here would mean `explain` and the
                    # pack agreeing by accident rather than by construction.
                    out[key] = raw
            else:
                out[key] = default
    if problems:
        warnings.append("; ".join(problems))
    out["_pack"] = pid
    out["_problems"] = problems
    out["_warnings"] = warnings
    return out


def pace_classes(platform_id=None):
    """`{kind: {mode, gap_s, gap_knob, irreversible, decision, evidence}}`.

    One door for the answer, in the same shape as `knob_table`: whoever asks gets
    the pack resolved first, so a pack cannot be half-installed with half a
    pacing answer. `{}` is the honest result for a pack that ships no pace
    classes — facebook's, and facebook's — and the core must read that as "the
    lognormal ruler is the whole rule", never as "no pacing".

    A mode the core has not been told about is not quietly mapped to something
    familiar: `next_pace_time` (soc/core/pacer.py) reads `mode` literally, and a
    pack that invents a fourth mode gets a loud answer rather than a guess that
    looks like pacing happened.
    """
    pid = str(platform_id or active_id() or "").strip().lower()
    if not pid or pid not in known():
        return {}
    pack = resolve(pid)
    fn = getattr(pack, "pace_class", None)
    if not callable(fn):
        return {}
    out = fn()
    if not isinstance(out, dict):
        raise PackError(f"pack {pid}.pace_class() returned {out!r}, not a dict")
    return {str(k): dict(v) for k, v in out.items() if isinstance(v, dict)}


# ------------------------------------------------------------- engine helpers
def container_key(raw):
    """Normalise a target into this platform's container key ("" = nothing)."""
    return str(active().container_key(raw) or "")


def container_prefixes():
    return tuple(active().container_prefixes())


def is_container_key(raw):
    """Cheap "already a key?" test — the guard asks it before re-normalising a
    key that a work order handed back, and every pack's own key passes it."""
    raw = str(raw or "")
    return bool(raw) and raw.startswith(container_prefixes())


def classify_container(key):
    """-> {"kind": str, "addressable": bool}; a pack's answer, never a guess."""
    out = active().classify_container(key)
    if not isinstance(out, dict):
        raise PackError(f"pack {active_id()}.classify_container({key!r}) "
                        f"returned {out!r}, not a dict")
    return {"kind": str(out.get("kind") or "other"),
            "addressable": bool(out.get("addressable"))}


def permalink_ids(url):
    """(post_id, comment_id) if this platform reads ids out of URLs; ("","")
    otherwise, which is the honest answer for a platform whose ingest already
    extracted the id itself."""
    fn = getattr(active(), "permalink_ids", None)
    if not fn:
        return "", ""
    pair = fn(url)
    if not isinstance(pair, (tuple, list)) or len(pair) != 2:
        raise PackError(f"pack {active_id()}.permalink_ids({url!r}) returned "
                        f"{pair!r}; it must return (post_id, comment_id)")
    return str(pair[0] or ""), str(pair[1] or "")


def law_note(pack_id=None):
    return _LAW_NOTE.get(pack_id or active_id(), "")


def describe(cfg=None):
    """What `status` shows: the platform this deployment is on, where the choice
    came from, and every platform it could be on instead. An operator deciding
    whether to switch must be able to see the alternatives from the same place
    that says what switching would cost them."""
    pid = bind(cfg) if cfg is not None else active_id()
    try:
        m = resolve(pid)
        detail = {"id": pid, "display_name": str(m.display_name),
                  "source": active_source(), "ok": True,
                  "container_prefixes": list(m.container_prefixes()),
                  "container_law": law_note(pid),
                  "knows_permalink_ids":
                      callable(getattr(m, "permalink_ids", None)),
                  # ⑥: the dials this platform contributes, so `status` answers
                  # "what can I turn on this platform?" without the reader having
                  # to already know the key names — the same reason `config show`
                  # was fixed to list `[platform]` and `[output]`.
                  "knob_sections": sorted(knob_table(pid)),
                  "knobs": sorted(k for row in knob_table(pid).values()
                                  for k in row)}
    except PackError as e:
        detail = {"id": pid, "display_name": "", "source": active_source(),
                  "ok": False, "problem": str(e),
                  "container_prefixes": [], "container_law": "",
                  "knows_permalink_ids": False, "knob_sections": [],
                  "knobs": []}
    detail["known"] = sorted(known())
    detail["origin"] = origin(pid)
    return detail


def atoms_note():
    """A sentence about what the active pack can say 'no' about. Asked by `status`
    and `doctor`, because the interesting question about a platform pack is not
    only whether it can name its containers — it is whether it has any way at all
    to say "the site will refuse this text", which is the difference between a
    draft that is refused up front and an attempt that is thrown away at submit
    time against a live account. A pack that declares neither hook is not broken
    (facebook got along on core holds plus its rules engine); it just has no third
    answer, and the operator should be able to see that instead of discovering it
    the first time the platform says no to us."""
    pid = active_id()
    try:
        from . import atoms
        rows = [a for a in atoms.described() if a["owner"] == f"pack:{pid}"]
    except Exception as e:
        return f"atoms could not be read ({e})"
    blocks = [a["id"] for a in rows if a["tier"] == "block"]
    holds = [a["id"] for a in rows if a["tier"] == "hold"]
    if not rows:
        return (f"pack {pid} contributes no gate atoms: nothing here can ever "
                f"answer 'block', so a text the site would refuse burns a send "
                f"attempt and marks the account instead of being stopped up "
                f"front — the pack author decides which of its rules are "
                f"physics; declare text_limits() or gate_atoms() to say so")
    return (f"pack {pid} contributes {len(rows)} atom(s): "
            f"{len(blocks)} block ({', '.join(blocks) or 'none'}), "
            f"{len(holds)} hold ({', '.join(holds) or 'none'})")


def _str_list(value):
    """A declared list, or nothing. A pack that says `problems: None` or hands us
    a bare string is not worth dying over, but the doctor must not print `None`
    to an operator either."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    return [str(value)]


def _bad_pack_row(pid, why):
    """One red row naming a badly declared answer, so a pack cannot take the whole
    report down with it."""
    return {"name": "pack doctor checks", "ok": False,
            "detail": f"{pid}: doctor_checks() is declared but unusable",
            "problems": [why], "warnings": [], "notes": []}


def tool_verbs():
    """Verbs the active pack runs itself, by name.

    `login` and `x-probe` are not data-plane verbs: they drive whatever
    interaction this platform offers a human, and they print what that
    platform's own report contains. Before M2 the core imported a platform
    module to run them, which meant - measured - that a PTT deployment running
    `facebook login` opened a Chromium window and logged into Facebook.

    An entry is a callable taking (app, args) and returning
    (payload, lines, rc). The pack supplies the words and the exit code; the
    core does the printing, so `--json` and the rc dialect still apply. A pack
    that declares nothing, or declares it badly, offers none of them, and the
    verb says so instead of driving somebody else's site.
    """
    m = active()
    fn = getattr(m, "tool_verbs", None)
    if not callable(fn):
        return {}
    try:
        got = fn()
    except Exception:  # noqa: BLE001  (a missing verb, not a failed round)
        return {}
    if not isinstance(got, dict):
        return {}
    return {k: v for k, v in got.items()
            if isinstance(k, str) and callable(v)}


def collect_phase(spec):
    """Run one mode C collect pass on the browser the core already owns.

    A mode C round is `collect -> patrol -> drain`, and "collect" is one
    platform's loop — its crawler, its row shape, its DB. So the question
    ("run your read loop on this page, write your DB, and tell me what you
    kept") goes to the pack, and what stays in the engine is what the engine
    owns: which containers to ask for, how many per round, when to stop, and
    how the answer is reported. `soc/core/step.py` imports no platform module
    to get here, which is the whole point — the same reason `doctor_checks`
    and `tool_verbs` exist.

    `spec` is a plain dict the core builds: `ctx` and `page` (the shared
    Playwright context and page from the core's own `BrowserSession` — never a
    second browser), `topics` (`{name: [query, ...]}`), `state_root`, `plan`
    (the resolved `AccountPlan`, which is where mode and identity come from),
    `started_at`, `cadence_s`, and `engine` (the offline seam: a stub engine
    from a test or a playtest harness, or None for the platform's real one).

    The pack answers with a dict of its own bookkeeping (`db`, `out_dir`,
    `posts`, `groups`, `rows_in`, `rows_kept`, `rows_rejected`, `refusal_rate`,
    `reason_counts`, `run_id`) and raises when the pass failed: the round
    records that and answers non-zero, so a collect that did not happen is
    never read as a successful round. A pack that ships no collect phase
    answers None — and the caller names that as a problem rather than
    reporting a quiet zero, because a mode C deployment on a platform with no
    crawler is a configuration mistake, and the no-substitution law does not
    allow the engine to improvise somebody else's crawler.
    """
    m = active()
    fn = getattr(m, "collect_phase", None)
    if not callable(fn):
        return None
    return fn(spec)


def discover_containers(spec):
    """Read the account's own containers (groups, Pages) from the platform.

    The first run of a deployment should not start with a person pasting URLs:
    the account already knows what it joined, and only the platform knows where
    that list is and what its links look like. So `scope discover` asks the
    pack, and the pack answers with `{"found": [candidate dicts], "errors":
    [{"source": ..., "error": ...}]}` (`key`, `kind`, `url`, `name`,
    `membership`, `found_on` per candidate). A bare candidate list is still
    accepted (the pre-errors shape); errors are per-source failures that
    must not discard another source's candidates. A pack that raises
    `ReadUnavailable` for every source fails the verb with that message.

    `spec` is the core's: `plan` (the resolved AccountPlan: mode, profiles,
    locks), `identity_cfg` (locale/timezone/channel), `headed`, and `pack`
    (the bound pack, so the container grammar is the deployment's own).

    A pack with no such capability answers None, and the verb says so: an
    empty list means "the pages listed nothing", which is a different sentence
    from "this platform cannot answer at all".
    """
    m = active()
    fn = getattr(m, "discover_containers", None)
    if not callable(fn):
        return None
    return fn(spec)


def doctor_checks(cfg):
    """The check rows the active pack asks the doctor to run, in the pack's words.

    This is the seam `soc/platforms/facebook/__init__.py` booked as "pack doctor
    checks", and it exists because the alternative had already shipped: the core
    hard-coded `from soc.platforms.facebook.browser import
    merged_selectors` inside `doctor.run()`, which meant every deployment on any
    platform got a Facebook row. A pack that declares no hook contributes no
    rows, which is the correct answer for a platform with no browser - the
    absence is the finding, not a gap to fill with someone else's defaults.

    A row is a dict with `name`, `ok` and `detail`, plus optional `problems`,
    `warnings` and `notes` (each a list of strings, or a bare string, or
    nothing). A pack that returns something else produces one red row naming the
    mistake instead of a traceback: the doctor is where an operator comes when
    something is already wrong, so it has to survive a badly declared answer.
    `atoms` applies the same rule to an atom that raises - a platform that
    crashes is refused, not waved through.
    """
    pid = active_id()
    try:
        fn = getattr(active(), "doctor_checks", None)
    except PackError as e:
        return [_bad_pack_row(pid, f"the pack could not be loaded: {e}")]
    if not callable(fn):
        return []
    try:
        rows = fn(cfg)
    except Exception as e:  # noqa: BLE001  (the doctor must outlive the pack)
        return [_bad_pack_row(
            pid, f"doctor_checks() raised {type(e).__name__}: {e}")]
    if not isinstance(rows, list):
        return [_bad_pack_row(
            pid, f"doctor_checks() returned {type(rows).__name__}, "
                 f"expected a list of row dicts")]
    out = []
    for row in rows:
        if not isinstance(row, dict) or "name" not in row or "ok" not in row:
            out.append(_bad_pack_row(
                pid, f"a declared row was {row!r}; a row needs name and ok"))
            continue
        out.append({"name": str(row["name"]), "ok": bool(row["ok"]),
                    "detail": str(row.get("detail", "")),
                    "problems": _str_list(row.get("problems")),
                    "warnings": _str_list(row.get("warnings")),
                    "notes": _str_list(row.get("notes"))})
    return out


# What a sentence about a post has to call things when the pack does not say.
# These are deliberately not Facebook's words: falling back to the default
# platform's vocabulary is exactly the bug this hook removes, and a third-party
# pack should not inherit it as a reward for not declaring.
GENERIC_NOUNS = {"comment": "發言", "post": "發文",
                 "send_past": "sent", "send_gerund": "sending"}


def nouns():
    """What this platform calls a post, a comment, the place it lives, and the
    act of sending it.

    The core writes the persona prompt - the sentences an outside agent is told
    to write from - and those sentences name things: "you see a {post} (from
    {place})", "someone replied under your {comment}". Naming is the pack's
    job, and until this hook existed the core named anyway. Measured: a PTT
    deployment with no container on the event was told its post came from a
    粉絲團/社團, which is Facebook's word for a Facebook thing.

    The same rule applies to the verb: Facebook *clicks* a button, PTT *pushes*
    an article, and a core sentence that says "nothing is clicked" is simply
    false on a platform with no browser. `send_past` and `send_gerund` are the
    two forms those sentences need.

    A pack answers with a dict - the slots are `place`, `comment`, `post`,
    `send_past` and `send_gerund` - and only has to answer the ones it has
    opinions about. The fallbacks are generic (`發言`/`發文` for the objects,
    `sent`/`sending` for the action) or, for `place`, the pack's own
    `display_name`, which is a fact the pack had to provide anyway. A hook that
    crashes or returns junk falls back the same way rather than taking the
    prompt down: a wrong noun is embarrassing, an unbuildable prompt is a failed
    round.
    """
    try:
        m = active()
    except Exception:  # noqa: BLE001  (a broken deployment still gets words)
        # `status` and `doctor` have to be able to report a deployment whose
        # `[platform] id` no longer resolves; a sentence in that report must not
        # be the thing that takes the report down.
        m = None
    table = {}
    fn = getattr(m, "nouns", None)
    if callable(fn):
        try:
            got = fn()
        except Exception:  # noqa: BLE001  (a wrong noun, not a failed round)
            got = None
        if isinstance(got, dict):
            table = {str(k): str(v).strip() for k, v in got.items()
                     if isinstance(v, str) and str(v).strip()}
    out = dict(GENERIC_NOUNS)
    out.update(table)
    if not out.get("place"):
        out["place"] = str(getattr(m, "display_name", "") or "").strip()
    return out
