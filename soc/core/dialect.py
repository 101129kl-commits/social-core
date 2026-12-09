"""One rc table, three voices, and a hole in the table is an error not a zero.

`docs/PLAN-v3.md` carried this table as prose for two milestones before
anything in the code implemented it. The reason the core needed it separated
from its verbs is the sentence right above the table:

    | core rc | 語意 | facebook | ptt |
    | 0 | 成功 | 0 | 0 |
    | 1 | 换策略 | 1 | 1 |
    | 2 | 要人決定 | 2 | 2 |
    | 3 | 網路/5xx/限流(退避) | 1(附 backoff_hint_s) | 3 |
    | 4 | 用法/引數錯 | 1 | 4 |
    | 5 | 當日讀取額度用盡 | 5 | 1(附 next_action) |

so one operation is "back off" to PTT and "give up and tell a human" to facebook,
and "you typed it wrong" is rc 4 over there and rc 1 over here. A verb that
picks a platform's number for itself makes the other platform's caller read the
wrong instruction; a core that returns *its* number and lets this table do the
translating is what lets `--dialect` exist at all.

The three voices are `facebook`, `ptt` and `core`:

* `facebook` is the shipped accent — 33 verbs, rc 0/1/2/5, a payload only for the
  verbs that already had one. It is deliberately **not** re-wrapped: 30+ tests
  and two SKILL.md files read `status`'s and `pending`'s payloads at the top
    level, so a voice that "tidied" the shape would be a breaking change
    dressed up as a flag. facebook's payloads are additive only, forever.
* `ptt` is PTT's frozen envelope (`{ok, command, meta, data, warning,
  next_action}` / `{ok:false, command, error{code, retryable, next_action},
  command, meta}`), quoted from `skills/ptt/scripts/lib/output.py`: optional
  keys are omitted rather than sent null, and the process exit code is the
  caller's signal, not a field. M1 will ship the verbs; the voice exists now so
  a pack can be tested against its contract before a single network call.
* `core` is the neutral voice: it reports the core's own number, unmapped, with
  the reason code and the structured next action, so cross-platform tooling
  (`soc status-all`, a dashboard, an orchestrator) can read any pack without
  knowing which accent that pack happens to speak.

Two rules this module exists to enforce:

1. **No silent zero.** `rc_for` raises for an unknown voice or a missing row.
   A mapping table that defaults missing rows to 0 reports "nothing worked" as
   "it succeeded", which is the one failure mode an automated caller cannot
   recover from.
2. **A pack names its own voice; the core never guesses it.** A platform pack
   may carry `voice = "facebook" | "ptt" | "core"`, validated at load time against
   this module (a pack that names a voice nobody has defined is refused when it
   loads, not when a user first pipes its output). The precedence is spelled out
   in `bind`: flag, then `$SOC_DIALECT`, then `[output] dialect`, then the
   pack's own voice, then `facebook` — and `status` says which of those five it was,
   because a caller that cannot tell *why* the output changed shape has no way
   to debug the thing that did change shape.
"""

import json
import os
import time

from . import packs, result
from .result import BUDGET, HUMAN, OK, SOFT, TRANSIENT, USAGE

CORE = "core"
FACEBOOK = "facebook"
PTT = "ptt"

# The neutral voice has to say that it did not translate, in the body rather than
# only in a flag the caller happened to pass: a payload that simply lacks a
# `mapping` key leaves a reader wondering whether the number underneath it was
# converted on the way out. Same sentence in both shapes, success and failure.
MAPPING_NONE = "none (--dialect core does not translate)"

# The table, as data. `docs/PROTOCOL.md` §3 and `docs/PLAN-v3.md` both quote
# this, and tests/test_core_result.py asserts every row against it, so the
# prose and the numbers can no longer drift apart by someone editing one of the
# three.
TABLE = {
    result.OK: {
        "meaning": "fine",
        FACEBOOK: 0, PTT: 0, CORE: 0,
        "facebook_note": "continue",
        "ptt_note": "continue",
    },
    result.SOFT: {
        "meaning": ("soft failure: the object is not what the caller assumed "
                    "(empty result, it moved, the deployment is not ready, "
                    "another round holds the lock)"),
        FACEBOOK: 1, PTT: 1, CORE: 1,
        "facebook_note": "fix what is missing; do not retry blindly",
        "ptt_note": "change strategy, or retry once",
    },
    result.HUMAN: {
        "meaning": "a human has to decide or act (gate hold, scope refusal, "
                   "credentials, 2FA, a guarded setting, the soft daily total)",
        FACEBOOK: 2, PTT: 2, CORE: 2,
        "facebook_note": "tell a human; stop retrying that object",
        "ptt_note": "blocked by policy or credentials — do not retry blindly",
    },
    result.TRANSIENT: {
        "meaning": "the network or the site is degraded (timeout, 5xx, rate "
                   "limit, selectors drifted)",
        FACEBOOK: 1, PTT: 3, CORE: 3,
        "facebook_note": ("give up this attempt, and `backoff_hint_s` in the payload "
                     "says when it is worth trying again"),
        "ptt_note": "degraded: retry later, with backoff",
    },
    result.USAGE: {
        "meaning": "the caller asked wrong: unknown verb or action, a value "
                   "outside its choices, a missing argument",
        FACEBOOK: 1, PTT: 4, CORE: 4,
        "facebook_note": ("one line on stderr naming the right spelling — the "
                     "shipped voice has always exited 1 for a bad verb or flag, "
                     "and its exit-code table never had a code for this at all"),
        "ptt_note": "usage, bad arguments",
    },
    result.BUDGET: {
        "meaning": "today's read allowance is spent; sending is unaffected",
        FACEBOOK: 5, PTT: 1, CORE: 5,
        "facebook_note": "stop reading today; sends are unaffected",
        "ptt_note": ("soft failure with a `next_action` that says so — PTT has "
                     "no code for a spent allowance, so it gets rc 1 plus the "
                     "instruction"),
    },
}

# What each voice promises about its payload, so `_show` and `die` can render
# without sprinkling `if voice == ...` through every verb.
VOICES = {
    FACEBOOK: {
        "label": "the shipped accent: 33 verbs, rc 0/1/2/5, domain-shaped "
                 "payloads, additive keys only)",
        "wraps": False,          # payloads stay exactly as the verbs wrote them
        "rc_in_payload": True,   # the three verbs that already embed rc do keep
                                 # embedding it — with this voice's number
        "next_action": "line",   # a paste-able command, which is what an facebook
                                 # operator's terminal and its SKILL.md both use
        "warning_key": "warnings",
        "optional_null": True,   # facebook payloads already carry nulls (draft.note)
    },
    PTT: {
        "label": "ptt (the frozen PTT skill envelope: {ok, command, meta, data, "
                 "warning, next_action}; rc is the exit code, never a field)",
        "wraps": True,
        "rc_in_payload": False,
        "next_action": "object",
        "warning_key": "warning",
        "optional_null": False,  # quoted from lib/output.py: optional fields
                                 # are omitted, never null
    },
    CORE: {
        "label": "core (the neutral voice: the core's own rc unmapped, plus "
                 "reason_code and the structured next action)",
        "wraps": True,
        "rc_in_payload": True,
        "next_action": "both",
        "warning_key": "warnings",
        "optional_null": False,
    },
}

ORDER = (FACEBOOK, PTT, CORE)

ENV_VAR = "SOC_DIALECT"


class DialectError(ValueError):
    """A voice was named that this build does not define, or the table has no
    row for a core answer. Loud on purpose: the alternative is an exit code
    nobody chose."""


def known():
    return list(ORDER)


def rc_for(voice, core_rc):
    """Translate one core answer into this voice's number.

    Two failures raise rather than guess. An unknown voice is a typo in a pack
    or a flag. A missing row means someone added a core rc (or a voice) without
    saying what it becomes — and a table that filled that hole with 0 would be
    reporting success to exactly the caller that most needs to be told the
    operation did not happen.
    """
    if voice not in VOICES:
        raise DialectError(f"unknown output dialect {voice!r}; this build "
                           f"knows: {', '.join(known())}")
    row = TABLE.get(int(core_rc))
    if row is None:
        raise DialectError(f"core rc {core_rc} has no row in the dialect table; "
                           f"the table is the only thing allowed to pick a "
                           f"process exit code, and a row for it must be "
                           f"written before a verb can produce one")
    if voice not in row:
        raise DialectError(f"core rc {core_rc} has no mapping for dialect "
                           f"{voice!r} (rows carry: "
                           f"{', '.join(k for k in row if k in VOICES)})")
    return int(row[voice])


def exit_code(res, voice=None):
    """The process exit code for a result under a voice."""
    voice = voice or active()
    if voice == CORE:
        # `--dialect core` means "do not translate", which is the one clause of
        # the contract that costs something here: a caller that pipes two
        # platforms together has to read six numbers instead of four, and it
        # gets the truth in exchange.
        return int(res.rc)
    return rc_for(voice, res.rc)


def line_for(res, voice=None):
    """What to show a human when the machine payload is not being asked for."""
    voice = voice or active()
    if res.msg:
        return res.msg
    return TABLE.get(res.rc, {}).get("meaning", "") or res.reason


def action_line(res, voice=None):
    """Render a structured next action the way this voice says one."""
    act = res.next_action or {}
    if not act.get("verb"):
        return ""
    voice = voice or active()
    shape = VOICES[voice]["next_action"]
    args = " ".join(str(a) for a in act.get("args") or [])
    line = f"{act['verb']} {args}".strip()
    if shape == "line":
        return line
    out = {"verb": act["verb"], "args": list(act.get("args") or [])}
    if act.get("why"):
        out["why"] = act["why"]
    if shape == "both":
        out["line"] = line
    return out


def envelope(res, *, voice=None, verb="", elapsed_ms=None):
    """The payload for voices that wrap, in that voice's shape.

    The field order follows each contract rather than the core's own naming:
    PTT's frozen envelope calls the verb `command`, keeps rc out of the payload
    entirely, spells its warning list `warning` (singular, as shipped), and
    omits optional keys instead of sending nulls. The neutral voice keeps the
    core's words and adds the number it would have exited under the deployment's
    own voice, because a support question about "why did the shape change" is
    almost always a question about which voice was in force.
    """
    voice = voice or active()
    if voice not in VOICES:
        raise DialectError(f"unknown output dialect {voice!r}")
    res.verb = res.verb or verb
    out = VOICES[voice]
    act = action_line(res, voice)
    warn_key = out["warning_key"]
    if res.ok:
        payload = {"ok": True}
        if voice == PTT:
            payload["command"] = res.verb
        elif voice == CORE:
            payload["verb"] = res.verb
            payload["rc"] = int(res.rc)
            payload["reason_code"] = res.reason
            payload["mapping"] = MAPPING_NONE
        else:
            payload["ok"] = True
            payload["rc"] = exit_code(res, voice)
            payload["msg"] = res.msg
            payload["reason_code"] = res.reason
        if res.msg and voice != FACEBOOK:
            payload["msg"] = res.msg
        if res.data:
            payload["data"] = res.data
        elif voice == PTT and VOICES[voice]["optional_null"]:
            payload["data"] = {}
        if res.warnings:
            payload[warn_key] = list(res.warnings)
        if act:
            payload["next_action"] = act
        if res.backoff_hint_s is not None:
            payload["backoff_hint_s"] = res.backoff_hint_s
        if voice == CORE:
            payload["human_job"] = bool(res.human_job)
        if voice == PTT:
            payload["meta"] = _meta(elapsed_ms)
        return payload
    # failure form
    if voice == PTT:
        err = {"code": res.reason, "message": res.msg or res.reason,
               "retryable": bool(res.retryable)}
        if act:
            err["next_action"] = act
        if res.backoff_hint_s is not None:
            err["backoff_hint_s"] = res.backoff_hint_s
        # `data` is the one additive thing ⑤ puts on a PTT failure that the
        # frozen reference envelope does not show — and it is additive on
        # purpose. PTT's own contract omits optional keys rather than sending
        # nulls, and a reader that branches on `ok`/`error.code` keeps working,
        # while a caller that switched from facebook to PTT does not lose the facts a
        # failed verb already had: `facebook doctor` prints its whole report and exits
        # 1, and a PTT deployment's health report that answers "what is wrong"
        # with a code and nothing else is strictly less useful than the facebook one
        # it replaced. The neutral voice and facebook both keep it, so this is also the
        # only way the three voices can be pointed at the same operation and still
        # describe the same event.
        out = {"ok": False, "command": res.verb, "error": err,
               "meta": _meta(elapsed_ms)}
        if res.data:
            out["data"] = res.data
        if res.warnings:
            out[warn_key] = list(res.warnings)
        return out
    payload = {"ok": False, "reason_code": res.reason,
               "msg": res.msg or res.reason}
    if voice == CORE:
        payload["rc"] = int(res.rc)
        payload["verb"] = res.verb
        payload["retryable"] = bool(res.retryable)
        # Same key set as the success form. A reader of the neutral voice should not
        # have to handle two shapes for one voice, and "did this number come from a
        # translation?" is a question worth being able to ask of any answer.
        payload["mapping"] = MAPPING_NONE
        payload["human_job"] = bool(res.human_job)
    else:
        payload["rc"] = exit_code(res, voice)
    if res.data:
        payload["data"] = res.data
    if res.warnings:
        payload[warn_key] = list(res.warnings)
    if act:
        payload["next_action"] = act
    if res.backoff_hint_s is not None:
        payload["backoff_hint_s"] = res.backoff_hint_s
    if voice == PTT:
        payload["meta"] = _meta(elapsed_ms)
    return payload


def _looks_like_a_result(obj):
    return isinstance(obj, (result.CoreResult, result.Fault)) or (
        hasattr(obj, "rc") and hasattr(obj, "msg"))


def payload_for(obj, *, json_out=True, verb="", res=None, elapsed_ms=None):
    """What to print as JSON for whatever a verb handed back, or None when the
    human rendering (the verb's own lines) should be printed instead.

    Two things are threaded through here that used to be decided in two places,
    and the split is the reason `status --json` used to be able to say "fine" in
    its body while the process exited 1:

    * `obj` is what the verb has always printed — for most verbs a domain
      payload (`status`'s dict, `pending`'s list). Under facebook it goes out
      verbatim, because 30+ tests and two skill files read those shapes today
      and a flag that only chooses a voice must not re-nest them.
    * `res` is the result the verb is about to return — the thing that knows the
      core answer and the reason code. The wrapping voices print *that*, with
      `obj` as its data, so an envelope's `ok`/`rc` can never disagree with the
      exit code the same run produces. Without `res` the shape still works: the
      object being a result (as with `answer`) is the ordinary case.

    A voice that wraps nothing never re-wraps a domain payload; a voice that
    wraps does it for every verb, which is precisely what the neutral contract
    offers: one shape, every verb, no per-platform reader.
    """
    if not json_out:
        return None
    voice = active()
    if voice not in VOICES:
        raise DialectError(f"unknown output dialect {voice!r}")
    wraps = VOICES[voice]["wraps"]
    if res is not None and _looks_like_a_result(res):
        decided = result.normalize(res, verb=verb)
        if not wraps:
            return obj if not _looks_like_a_result(obj) else envelope(
                decided, voice=voice, verb=verb, elapsed_ms=elapsed_ms)
        if isinstance(obj, dict) and obj:
            decided.data = dict(obj)         # the domain payload becomes data
        return envelope(decided, voice=voice, verb=verb, elapsed_ms=elapsed_ms)
    if _looks_like_a_result(obj):
        return envelope(result.normalize(obj, verb=verb), voice=voice,
                        verb=verb, elapsed_ms=elapsed_ms)
    if wraps:
        return envelope(result.ok(verb=verb,
                                  data=(obj if isinstance(obj, dict)
                                        else {"items": obj})),
                        voice=voice, verb=verb, elapsed_ms=elapsed_ms)
    return obj                                # facebook: exactly what the verb wrote


def show(a, obj, *lines, res=None, indent=1):
    """Print one verb's output, in the voice this process speaks.

    This used to be three copies of the same seven lines — one in `cli.py`, one
    in `verbs_setup.py`, and `verbs_data.py` importing the second, with a comment
    in the third saying that importing rather than copying is the point. It was,
    and then ⑤ changed what a payload means across three voices; three copies is
    how two halves of one CLI stop agreeing about what `--json` means. So there
    is one function now, and `tests/test_core_result.py` asserts that facebook's two
    `_show` names are this same object — a delegating copy drifts exactly as
    slowly as an independent one, and a name that points at the same function
    cannot.

    The human lines come from the caller on purpose: a person wants "what just
    happened" in that verb's own words, which no generic renderer can supply.
    """
    payload = expand(payload_for(obj, json_out=bool(getattr(a, "json", False)),
                                 verb=getattr(a, "cmd", "") or "", res=res))
    if payload is None:
        if lines:
            for ln in lines:
                print(expand(ln))
            mark_printed()
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=indent,
                         default=str))
        mark_printed()


def fault_payload_for(res, *, json_out=True, elapsed_ms=None):
    """The payload for a fault that never reached a verb's own printing — a
    pack that will not load, a lock held by another round, a `die()`.

    facebook's habit for those is one line on stderr and nothing on stdout, which is
    fine for a person and useless to a caller that asked for JSON: the reader
    gets an empty document and has to guess from an exit code. So under facebook the
    habit is kept (this returns None, and `cli` writes the stderr line), while
    the wrapping voices get their normal failure envelope on stdout — where a
    PTT caller already expects it, because PTT's own contract never writes
    failures anywhere else.
    """
    if not json_out:
        return None
    if not VOICES[active()]["wraps"]:
        return None
    return expand(envelope(res, voice=active(), verb=res.verb,
                          elapsed_ms=elapsed_ms))


def usage_failure(voice, *, verb="", message="", json_out=False):
    """`(exit code, line to print)` for a command line that never reached a verb.

    argparse decides when this happens — before any result exists, before the
    precedence ladder can run, because the file that would have named a voice may
    not even have been read. The number still comes from the table, and the keys
    are still the keys that voice uses everywhere else: a caller that asked for
    JSON gets JSON in a voice that speaks JSON, because prose on stdout is exactly
    where their parser dies. `message` is what argparse said, when `main` managed
    to keep it: it names the bad verb and lists the verbs that exist, which is
    worth more than any sentence this module could write about the same failure.
    """
    rc = rc_for(voice, USAGE)
    line = message or "the command was not understood"
    reason = "usage_verb" if "invalid choice" in line or "argument verb" in line \
        else "usage_parse"
    if not VOICES[voice]["wraps"]:
        return rc, f"{voice}: {line} (exit {rc}, a usage error, not something to " \
                   f"retry)"
    if not json_out:
        return rc, f"{voice}: {line} \u2014 in {voice}'s numbers this is exit {rc}, " \
                   f"and the reason is a usage error, not something to retry"
    if voice == PTT:
        body = {"ok": False, "command": verb, "error": {"code": reason,
                                                        "message": line,
                                                        "retryable": False},
                "meta": _meta(None)}
    else:
        body = {"ok": False, "verb": verb, "reason_code": reason, "msg": line,
                "rc": int(rc), "retryable": False, "human_job": False,
                "mapping": MAPPING_NONE}
    return rc, json.dumps(body, indent=2, ensure_ascii=False)


def _meta(elapsed_ms):
    """PTT's timing block, quoted from its own _meta(): ms, one key, present."""
    return {"elapsed_ms": int(elapsed_ms if elapsed_ms is not None
                               else max(0, round((time.monotonic() - _T0)
                                                 * 1000)))}


_T0 = time.monotonic()


def mark():
    """Called once per process run by `main`, so a voice that reports timing
    measures the operation and not the interpreter's start-up."""
    global _T0
    _T0 = time.monotonic()


# ----------------------------------------------------------------- selection
_ACTIVE = {"voice": FACEBOOK, "source": "built-in default", "json": False,
           "problem": ""}
_PRINTED = {"yes": False}


def mark_printed():
    """Called by whatever writes a verb's output.

    `main` needs to know whether anything has been said yet, because a fault
    raised before a verb printed (a pack that will not load, a lock held by
    another round, a `die()`) is a different situation from a fault a verb
    reported on its own terms — and printing an envelope on top of a payload that
    already went out is how a caller ends up with two documents in one run on
    stdout. It is a module-level flag rather than a return value because the
    printing happens deep inside verbs, in three different modules, and the
    alternative was threading a boolean through 28 signatures.
    """
    _PRINTED["yes"] = True


def printed():
    return bool(_PRINTED["yes"])


def bind(cfg, *, flag=None, json_out=False, env=None, script_default=None):
    """Resolve which voice this process speaks, and remember who chose it.

    Precedence, first hit wins: `--dialect`, `$SOC_DIALECT`, `[output] dialect`
    in the layered config, the console script's own voice, the active platform
    pack's `voice`, then `facebook`. Every layer is allowed to be wrong in exactly one
    way — naming a voice this build does not have — and all six are visible to
    `describe()`, because "the JSON changed shape and I don't know why" is the
    failure mode a flag like this would otherwise create.

    A console script's voice (`soc` exists to speak the neutral shape; `ptt` in
    M1 will speak PTT's) sits under the operator's choices and over the pack's:
    somebody who typed `soc status` asked for the neutral shape on purpose, while
    a line in config.toml is a standing decision and outranks a script name.
    """
    env = os.environ.get if env is None else env
    # One voice, one statement per run. `main` may be called again inside the
    # same process — the test harness runs the CLI in-process, hundreds of times,
    # and each run is its own statement on stdout — so the "has this run printed
    # anything yet" flag is cleared here, where a run's voice is decided.
    _PRINTED["yes"] = False
    want, source = None, ""
    if flag:
        want, source = str(flag), "--dialect flag"
    elif env(ENV_VAR):
        want, source = str(env(ENV_VAR)), f"${ENV_VAR}"
    else:
        from_cfg = ""
        if cfg is not None:
            from_cfg = str((getattr(cfg, "output", None) or {}).get("dialect")
                           or "")
        if from_cfg:
            want, source = from_cfg, "[output] dialect in config"
        elif script_default:
            want, source = str(script_default), "the console script's own voice"
        else:
            pack_voice = ""
            try:
                pack_voice = str(getattr(packs.active(), "voice", "") or "")
            except Exception:                 # a broken pack is its own story
                pack_voice = ""
            if pack_voice:
                want, source = pack_voice, "the platform pack's own voice"
    if want is None:
        _ACTIVE.update({"voice": FACEBOOK, "source": "built-in default",
                        "json": bool(json_out), "problem": ""})
        return dict(_ACTIVE)
    if want not in VOICES:
        # The voice that was asked for cannot be used. Silently using the next
        # one down would be the same quiet substitution ③ refused for
        # `[platform] id`, so the difference is made loud either way — and who
        # gets told depends on who is standing in front of the command.
        #
        # A `--dialect` the caller just typed: they are here, they asked for that
        # shape, and no other answer tells them their ask failed, so it raises
        # and exits in the accent the *other* layers settled on (the broken layer
        # cannot be the one that defines a number).
        #
        # A voice written in config.toml, or exported in the environment: that
        # somebody is not here, and raising would mean the tool cannot run
        # `config set` to repair its own config file — a typo in one line would
        # brick a deployment whose whole purpose is reporting typos. So answer in
        # the next viable voice, record the problem, and let `status` (which
        # already lists the bad written value as a config problem), `doctor` and
        # stderr all say what was refused and how to fix it.
        err = DialectError(
            f"output dialect {want!r} (from {source}) is not one of "
            f"{', '.join(known())}. `status --json` prints which voices exist "
            f"and `config explain output.dialect` says what choosing one "
            f"changes.")
        err.viable = _fallback(cfg, skip=(source,), env=env, json_out=json_out,
                               script_default=script_default)
        _ACTIVE.update(err.viable)      # so rendering the complaint speaks a
                                        # voice that exists, not the broken one
        _ACTIVE["problem"] = str(err)
        if source == "--dialect flag":
            raise err
        return dict(_ACTIVE)
    _ACTIVE.update({"voice": want, "source": source, "json": bool(json_out),
                    "problem": ""})
    return dict(_ACTIVE)


def _fallback(cfg, *, skip=(), env=None, json_out=False, script_default=None):
    """Resolve the voice the remaining layers agree on, ignoring the layers in
    `skip` (the one that named something impossible)."""
    env = os.environ.get if env is None else env
    if "--dialect flag" not in skip and env(ENV_VAR):
        want = str(env(ENV_VAR)).strip().lower()
        if want in VOICES:
            return {"voice": want, "source": f"${ENV_VAR}",
                    "json": bool(json_out)}
    if "[output] dialect in config" not in skip and cfg is not None:
        want = str((getattr(cfg, "output", None) or {}).get("dialect")
                   or "").strip().lower()
        if want in VOICES and want:
            return {"voice": want, "source": "[output] dialect in config",
                    "json": bool(json_out)}
    if "the console script's own voice" not in skip and script_default:
        want = str(script_default).strip().lower()
        if want in VOICES:
            return {"voice": want, "source": "the console script's own voice",
                    "json": bool(json_out)}
    if "the platform pack's own voice" not in skip:
        try:
            want = str(getattr(packs.active(), "voice", "") or "").lower()
        except Exception:
            want = ""
        if want in VOICES and want:
            return {"voice": want, "source": "the platform pack's own voice",
                    "json": bool(json_out)}
    return {"voice": FACEBOOK, "source": "built-in default", "json": bool(json_out)}


PROG = {FACEBOOK: "facebook", PTT: "ptt", CORE: "soc"}


def prog():
    """The name a person should type for the voice currently in force.

    `soc status` under the ptt voice that tells somebody to run `facebook consent
    grant` is not a cosmetic slip: the deployment has a voice, the answer is
    already written in it, and then the instruction is handed back in a third
    one. `cli.main` already derives the program name from the same layers as
    the accent (see the comment there: "the voice an answer arrives in, and
    the name printed in a usage error, must come from the same layers") - this
    is that table, in the one place it can live, so a sentence about what to
    type can ask the voice instead of quoting facebook's.

    Unbound, `active()` answers facebook - the shipped default - so this returns
    the same string the core used to hard-code, and an facebook deployment sees no
    change at all.
    """
    return PROG.get(active(), FACEBOOK)


def cmd(rest):
    """One command line, in the voice in force: `cmd("consent grant")`."""
    return prog() + " " + rest


PROG_TOKEN = "%PROG%"
# argparse writes its own help, before `expand` can see any string. Those
# literals use a token without `%` (argparse treats `%` as its own formatting),
# and `build_parser` fills it with the name somebody typed. The same token is
# accepted here so a sentence built for help can also travel as a payload.
PROG_TOKEN_HELP = "@PROG@"


def expand(obj):
    """Fill every program-name placeholder in something about to be shown.

    A core sentence that names a command cannot ask `prog()` where it is
    written: most of those sentences are module-level constants, built while
    the module loads, long before a config file has named a voice. Ask early
    and facebook's name is frozen into a `ptt` answer - which is the bug this
    replaces (measured: a PTT deployment was told ten times to run `facebook persona
    use`, `facebook scope add`, `facebook consent grant`). So a sentence writes the
    placeholder and the print layer fills it in, once, for every shape it
    travels in: a line for a person, a field in a JSON payload, a stderr line
    from `die`. Under the shipped voice the replacement is the identity, so an
    facebook deployment reads exactly what it always read.
    """
    if isinstance(obj, str):
        return obj.replace(PROG_TOKEN, prog()).replace(PROG_TOKEN_HELP, prog())
    if isinstance(obj, dict):
        return {k: expand(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [expand(v) for v in obj]
    return obj


def active():
    return _ACTIVE["voice"]


def active_source():
    return _ACTIVE["source"]


def active_problem():
    """The voice that was refused, or "".

    Held out separately from `active_source()` because the two answers are both
    needed at once: what is being spoken, and what somebody asked for that this
    build cannot speak. Reporting only the first is how a config typo ends up
    looking like a deliberate choice.
    """
    return _ACTIVE.get("problem", "")


def json_mode():
    return bool(_ACTIVE["json"])


def reset():
    _ACTIVE.update({"voice": FACEBOOK, "source": "built-in default", "json": False,
                    "problem": ""})
    _PRINTED["yes"] = False


def describe(cfg):
    """The block `status` prints, so a reader can tell which voice is in force
    and who chose it without diffing two payloads to work it out."""
    voice = active()
    row = TABLE
    return {
        "voice": voice,
        "chosen_by": active_source(),
        "refused": active_problem(),
        "meaning": VOICES[voice]["label"],
        "alt_voices": [v for v in known() if v != voice],
        "pack_voice": str(getattr(_safe_pack(), "voice", "") or ""),
        "knob": "output.dialect",
        "env": "$" + ENV_VAR,
        "rc_table": [{"core_rc": rc, "meaning": row[rc]["meaning"],
                      "voice_rc": row.get(voice),
                      "all_voices": {v: row[v] for v in ORDER if v in row}}
                     for rc in sorted(row)],
    }


def _safe_pack():
    try:
        return packs.active()
    except Exception:
        return None


def table_note():
    """The table as one line per row, for `--help`, `config explain` and
    `doctor` to quote from the same object instead of restating it."""
    out = []
    for rc in sorted(TABLE):
        row = TABLE[rc]
        cells = ", ".join(f"{v} {row[v]}" for v in ORDER if v in row)
        out.append(f"  core rc {rc} = {row['meaning']} -> {cells}")
    return "\n".join(out)
