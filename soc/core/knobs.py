"""The knob registry: every setting as data, so the tool can talk about its
own configuration.

Why a table and not just code that reads config: four separate needs all
point at the same information, and duplicating it is how drift starts.

  * `facebook config explain <key>` — what does this knob do, what is the default,
    which module actually reads it, does changing it need your consent.
  * `facebook config set <key> <value>` — is the key spelled right (difflib
    suggestions), and is the value the right type (a bad `[tz]` used to be
    accepted and then quietly fall back to the host clock).
  * `facebook doctor` — an unknown key is a setting that silently does nothing,
    which is the single most common way a deployment stops matching intent.
  * `facebook consent` — the hash of "what you agreed to" is the *guarded* subset
    of this table plus the state that decides what may be touched.

Defaults are never duplicated here: they are resolved from the DEFAULT_*
tables in config.py and the Limits dataclass, so changing a shipped default
cannot leave a stale number in the explanation.
"""

import difflib
import re
from dataclasses import MISSING, fields as dc_fields

from . import account_mode, packs, providers
from .config import (DEFAULT_BRIEFING, DEFAULT_CONSENT, DEFAULT_DIGEST,
                     DEFAULT_GATE, DEFAULT_NOTIFY, DEFAULT_OUTPUT, DEFAULT_READ,
                     DEFAULT_RESEARCH, DEFAULT_RETENTION, DEFAULT_SCOUT,
                     DEFAULT_WIND, DEFAULT_WORK, READ_ALIAS)
from .shared.pacing.config import Limits

# ---------------------------------------------------------------- types
BOOL, INT, FLOAT, STR, LIST = "bool", "int", "float", "str", "list"
# a table of name = number, e.g. [limits.send_caps] post = 3: the shape the
# per-platform caps take. Distinct from LIST because `config set` must not
# quietly write a string where the pacer wants a table.
MAP = "map"
SECONDS, HOURS, TZ, RANGE, NAME, PROVIDER, DAYS, MB, PATH = (
    "seconds", "hours", "tz", "range", "name", "provider", "days", "mb",
    "path")
# a platform pack id: validated against what the pack registry can actually load
# (dynamic, unlike `choices`, because a third-party pack adds a value without
# this file being edited)
PACK = "pack"

# Every type name the registry can spell. `packs._knob_law` validates a pack
# knob's declared type against this set rather than carrying its own list, and
# the set is derived from the constants above so adding a type cannot leave a
# second list behind — the pattern this repo has been applying to every registry-
# shaped thing since ③.
TYPES = frozenset({BOOL, INT, FLOAT, STR, LIST, MAP, SECONDS, HOURS, TZ, RANGE,
                   NAME, PROVIDER, DAYS, MB, PATH, PACK})

_HOURS_RE = re.compile(r"^\d{1,2}:\d{2}-\d{2,2}:\d{2}$")

PACE = "soc/core/pacer.py"
READERS_MOD = "soc/core/readers.py"
SCOUT_MOD = "soc/core/scout.py"
GATE_MOD = "soc/core/gate.py, soc/core/flow.py"
OBSERVE_MOD = "soc/core/observe.py"
NOTIFY_MOD = "soc/core/notify.py"
FLOW_MOD = "soc/core/flow.py, soc/core/pacer.py"
CONSENT_MOD = "soc/core/consent.py, soc/core/step.py"
STATE_MOD = "soc/core/state.py, soc/core/step.py"
BRIEFING_MOD = "soc/core/briefing.py, soc/core/step.py, soc/core/flow.py"
RESEARCH_MOD = ("soc/core/research.py, soc/core/verbs_data.py, "
                "soc/core/knowledge.py")
WIND_MOD = ("soc/core/wind.py, soc/core/step.py, soc/core/flow.py, "
            "soc/core/state.py")
PACKS_MOD = "soc/core/packs.py, soc/core/writers.py, soc/core/state.py"
DIALECT_MOD = "soc/core/dialect.py, soc/core/cli.py"

# Sections whose legal keys are whatever the registry documents, because their
# defaults live in code rather than in a shipped DEFAULT_* table. Spelled out on
# purpose: a generic "TABLE is enough for any section" fallback would silently
# narrow the allowed key set of every section that has knobs the shipped file
# does not mention.
REGISTRY_ONLY_SECTIONS = ("platform", "output")

# M0.2 ⑥: sections a platform pack contributes, discovered from the pack
# registry rather than listed here. The law is one sentence: **a pack's knobs
# live in a section named exactly its pack id**, so `[ptt]` belongs to the `ptt`
# pack, no pack can put a dial inside `[limits]`, and two packs can never
# disagree about who owns one key — the same ownership rule ④ wrote for gate
# atoms (`<platform>.<atom>`) and ⑤ for the accent, applied to settings.
# Derived from the registry for the same reason TOP_LEVEL now is: a section that
# is missing from a hand-written list is not reported as unknown, it is reported
# as a *top-level typo*, and the operator's `[ptt] min_push_gap_s = 45` line
# becomes "the core has no such setting" — a complaint about a setting that does
# exist, which is worse than silence.


def _known_sections():
    """Every section this process can see: the core's, plus every pack's.

    Not just the active pack's. `config explain fake.min_push_gap_s` is a legal
    question on a Facebook deployment — the knob exists, the reader is just not
    using it — and answering "no such section" to that is the same lie ⑤ found in
    `allowed()`: a door that says "does not exist" about something the build
    documents, validates and snapshots. The active-versus-in-force distinction
    belongs in the answer, not in whether the question is answerable at all.
    """
    out = set(TABLE) | set(REGISTRY_ONLY_SECTIONS)
    out |= _all_pack_sections()
    return out


def _safe_pack_id():
    """The active pack id, or "" when no pack can be resolved.

    This module runs inside `config explain` on a deployment whose platform is a
    typo, so "the pack cannot be loaded" is a fact to carry, not an exception to
    raise here — the caller has a config problem to print, and a traceback in the
    verb that explains config problems is ⑤'s complaint about `SystemExit` all
    over again.
    """
    try:
        return str(packs.active_id() or "")
    except Exception:
        return ""


def _safe_pack():
    try:
        return packs.active()
    except Exception:
        return None


def pack_sections(pack_id=None):
    """Sections contributed by a pack (default: the active one). Safe when no
    pack is loadable, which is the state a broken `[platform] id` leaves."""
    pid = str(pack_id or _safe_pack_id() or "")
    if not pid:
        return ()
    try:
        raw = packs.knob_table(pid)
    except Exception:
        return ()
    return tuple(s for s in (raw or {}) if str(s).strip())


def is_pack_section(section):
    """Is this section one a pack owns? True even for another platform's pack,
    so a written `[ptt]` under `[platform] id = facebook` is reported as the
    stale line it is rather than as a mystery key."""
    sect = str(section or "").strip().lower()
    if not sect or sect in TABLE:
        # a pack can never take a core section (load-time law), and the core
        # sections keep first refusal even if a third-party pack misbehaves
        return False
    return sect in _all_pack_sections()


def _all_pack_sections():
    """Sections owned by *any* known pack, not just the active one."""
    out = set()
    try:
        for pid in packs.known():
            try:
                out |= set(packs.knob_table(pid) or {})
            except Exception:
                continue
    except Exception:
        pass
    return {str(s).strip().lower() for s in out if str(s).strip()}


def _pack_entry(section, key):
    """Registry entry contributed by the pack that owns `section`."""
    entry = _pack_row(section).get(str(key or ""))
    return entry if isinstance(entry, dict) else None


def _pack_row(section):
    """The whole `{key: entry}` table a pack ships for `section`, or {}."""
    sect = str(section or "").strip().lower()
    pid = _active_owner(sect)
    if not pid:
        return {}
    try:
        return dict((packs.knob_table(pid) or {}).get(sect) or {})
    except Exception:
        return {}


def _active_owner(section):
    """Which *loadable* pack owns this section, preferring the active one."""
    sect = str(section or "").strip().lower()
    active = _safe_pack_id()
    if active and sect in pack_sections(active):
        return active
    for pid in sorted(_known_pack_ids()):
        try:
            if sect in (packs.knob_table(pid) or {}):
                return pid
        except Exception:
            continue
    return ""


def _known_pack_ids():
    try:
        return set(packs.known())
    except Exception:
        return set()


def _entry(section, key):
    """The registry entry for one knob: the core's if it has one, else the pack's.

    One accessor rather than four `(TABLE.get(section) or {}).get(key)` lines,
    which is how `[platform]` and `[output]` each managed to be validated by two
    of the three places that claimed to validate them. The core's table wins on a
    name clash even if a third-party pack ships the same section name, so a pack
    can never overrule a core knob — the same precedence ④ wrote for gate atoms.
    """
    entry = (TABLE.get(section) or {}).get(key)
    if entry is not None:
        return entry
    return _pack_entry(section, key)


def k(type, why, guarded, readers, unit="", choices=None, default=None,
      source=""):
    """One registry entry.

    Core entries leave `default` empty: `default_of` fills it from the shipped
    tables, so a default is never copy-pasted into two files. A **pack** entry
    carries its own default, because the core cannot know what PTT's push gap or
    Mastodon's rate window should be — and it must not invent one, which is ④'s
    rule about text limits applied to dials: a number the core makes up for a
    platform it has not met is a number nobody agreed to.

    `source` names the module that reads the knob in the pack's own tree
    (`platforms/ptt/...`), so `config explain` can point at the code that obeys
    the dial instead of saying "?" for every pack-contributed knob.
    """
    return {"type": type, "why": why, "guarded": guarded, "readers": readers,
            "unit": unit, "choices": choices, "default": default,
            "pack_source": source or ""}


def pack_knob(section, key, type, why, guarded=True, unit="", choices=None,
              default=None, source=""):
    """`((section, key), entry)` for one knob contributed by a platform pack.

    Packs get a builder rather than being handed `k()`, so the two things the core
    cares about stay the core's business: the **section** (the load-time law
    requires it to equal the pack's own id, so no pack can slip a dial inside
    `[limits]`) and the **reader string** (it has to name a path inside that pack's
    own tree, so `config explain` cannot be pointed at a core module the pack does
    not own). A pack that hand-rolls its own dict is bound by the same law, checked
    when it loads; this helper just makes the common case hard to get wrong and
    gives `explain` a real answer instead of "?" for every pack knob.
    """
    sect = str(section or "").strip().lower()
    entry = {"type": type, "why": str(why or "").strip(),
             "guarded": bool(guarded), "readers": str(source or "").strip(),
             "unit": str(unit or ""),
             "choices": tuple(choices) if choices else None,
             "default": default, "pack_source": str(source or "").strip()}
    return (sect, str(key or "").strip()), entry


# ------------------------------------------------------------------ table
# section -> key -> entry. A key that exists in the shipped defaults but is
# absent here is still legal (and still validated); it just gets the generic
# explanation, so forgetting to document a knob is visible in `explain` as
# "undocumented", not invisible.
TABLE = {
    # the dial that selects every other dialect: the pack named here owns the
    # container vocabulary now (M0.2 ③) and the verbs, gate atoms and action
    # kinds from M1/M2 on, so it is listed before the sections that only make
    # sense once a platform is chosen.
    "platform": {
        "id": k(PACK, "which platform pack this deployment talks to: it answers "
                      "what a container is (`container_key`), what a scope "
                      "entry may name and what kind it is, and where a URL "
                      "keeps its ids. One identity = one login = one queue = "
                      "one platform: switching it does not migrate your state, "
                      "and keys written in the previous pack's grammar never "
                      "match a target again, so it is guarded and doctor "
                      "warns when none of your containers survives the switch",
                True, PACKS_MOD),
        # The merged read side's browser ownership. It is read at load time
        # (`config.py` resolves the account plan here), which is why it has to be
        # in this registry too: a key the loader acts on but the registry does not
        # know is reported by doctor as a typo that "silently does nothing", on
        # the one setting that decides whether the scraper and the writer share a
        # profile. Guarded because changing it changes which browser identity
        # reads, which is a real change to what the account is asked to do.
        "account_mode": k(STR, "who owns the browser on the merged read side: "
                               "`A` = a separate persistent profile for reading "
                               "(`<identity>-read`), so the scraping and the "
                               "sending look like two browsers on one account; "
                               "`C` = one browser, the core owns it and the "
                               "reader shares the session. The setting the "
                               "`mode` verb writes, and the value the scraper's "
                               "DB records per run",
                          True, "soc/core/account_mode.py, "
                               "soc/platforms/facebook/browser/__init__.py",
                          choices=account_mode.MODES),
    },
    "output": {
        # M0.2 ⑤: which accent the output speaks. The registry lists the empty
        # string as a legal value on purpose: silence means "follow the active
        # platform pack", and a default that said `facebook` would report itself as a
        # decision somebody made — the same mistake ③ found in `platform_source`,
        # where a built-in default looked like an operator's choice.
        "dialect": k(STR, "which output voice to speak: `facebook` (the shipped "
                          "accent — rc 0/1/2/5, payloads shaped the "
                          "way each verb always shaped them, new keys added but "
                          "none renamed), `ptt` (the PTT skill's envelope: "
                          "{ok, command, meta, data, warning, next_action}, "
                          "where rc is the exit code and never a field), or "
                          "`core` (the neutral voice: the core's own rc "
                          "unmapped, plus reason_code and a structured next "
                          "action). Empty follows the platform pack, which for "
                          "Facebook is facebook. The rc mapping itself lives in "
                          "dialect.TABLE, one table for all three voices; "
                          "choosing a voice changes the shape of an answer and "
                          "which number a caller branches on, never what gets "
                          "sent, so this is not a guarded knob",
                     False, DIALECT_MOD, "", ("", "facebook", "ptt", "core")),
    },
    "top": {
        "identity": k(NAME, "which [[account]] row this deployment writes as; "
                      "one identity = one login = one queue", True, PACE),
        "tz": k(TZ, "the calendar the caps, active hours and digest hour obey "
                    "(NOT the host clock)", True, PACE),
        "locale": k(NAME, "UI language the browser provider expects; also "
                          "part of the browser fingerprint", True,
                    "soc/platforms/facebook/providers/browser"),
    },
    "limits": {
        "daily_comment_cap": k(INT, "how many replies may go out per day",
                               True, PACE, "replies"),
        "hourly_soft_cap": k(INT, "sends per hour before the pacer waits",
                             True, PACE, "replies"),
        "median_gap_s": k(SECONDS, "median wait between two sends; the gap "
                                   "distribution is log-normal around this",
                          True, PACE, "seconds"),
        "gap_sigma": k(FLOAT, "spread of that distribution; ~0.9 gives the "
                              "heavy tail humans have; near 0 means "
                              "metronome", True, PACE),
        "gap_floor_s": k(SECONDS, "never send faster than this", True, PACE,
                         "seconds"),
        "active_hours": k(HOURS, "the window sends happen in; outside it work "
                                 "is deferred without burning retries", True,
                          PACE),
        "weekend_rest": k(BOOL, "no sends on Sat/Sun", True, PACE),
        "send_caps": k(MAP, "per-action-kind daily caps: keys are the action "
                            "kinds the bound pack publishes (comment, post, "
                            "push...), a `total` key inside it is the "
                            "platform-wide day and overrides daily_comment_cap "
                            "as the number that stops a send; empty means one "
                            "shared cap for every kind", True, PACE,
                       "sends per kind per day"),
        "out_of_window_action": k(
            STR, "what happens to work that falls outside active_hours: "
                 "'wait' postpones it to the next opening without burning a "
                 "send attempt (the shipped behaviour; a blocked round would never "
                 "return), 'require_human' hands it to a person (what PTT "
                 "quiet hours do, because a push cannot be taken back)", True,
            "soc/core/pacer.py, soc/core/shared/queue/runner.py",
            choices=("wait", "require_human")),
        "react_mix_rate": k(FLOAT, "NOT WIRED today: nothing reads this, so "
                                   "changing it changes nothing (reactions "
                                   "need [write] react bound to api)", False,
                            "nobody (unwired)", "fraction"),
        # vestigial: the read budget actually lives in [read_budget]
        "daily_read_cap": k(INT, "NOT WIRED: the read budget is [read_budget]"
                                 ".daily_fetch_cap; this is a leftover field "
                                 "of the vendored Limits dataclass", False,
                            "nobody (vestigial)", "fetches"),
        "read_median_gap_s": k(SECONDS, "NOT WIRED: use [read_budget]"
                                        ".median_gap_s", False,
                               "nobody (vestigial)", "seconds"),
        "read_gap_sigma": k(FLOAT, "NOT WIRED: use [read_budget].gap_sigma",
                            False, "nobody (vestigial)"),
        "read_gap_floor_s": k(SECONDS, "NOT WIRED: use [read_budget].floor_s",
                              False, "nobody (vestigial)", "seconds"),
    },
    "read_budget": {
        "daily_fetch_cap": k(INT, "how many page loads per day the read side "
                                  "may do; reads stop at the cap, sends do "
                                  "not", True, READERS_MOD, "fetches"),
        "median_gap_s": k(SECONDS, "median wait between two reads (one "
                                   "sleep is capped at 180 s regardless)",
                          True, READERS_MOD, "seconds"),
        "gap_sigma": k(FLOAT, "spread of read gaps", True, READERS_MOD),
        "floor_s": k(SECONDS, "never read faster than this", True,
                     READERS_MOD, "seconds"),
        "active_hours": k(HOURS, "when reads may happen; empty = follow the "
                                 "send window", True, READERS_MOD),
    },
    "scout": {
        "patrol_median_s": k(SECONDS, "median time between two patrols of the "
                                      "SAME container; each container draws "
                                      "its own from this", True, SCOUT_MOD,
                             "seconds"),
        "gap_sigma": k(FLOAT, "spread of patrol intervals", True, SCOUT_MOD),
        "floor_s": k(SECONDS, "a container is never re-read faster than this",
                     True, SCOUT_MOD, "seconds"),
        "active_hours": k(HOURS, "when patrolling is allowed (wider than the "
                                 "send window on purpose: look early, answer "
                                 "later)", True, SCOUT_MOD),
        "inter_fetch_s": k(RANGE, "jitter range of the pause between fetches "
                                  "inside one round", True, SCOUT_MOD,
                           "seconds"),
        "max_new_events_per_fetch": k(INT, "how many new items one fetch may "
                                           "create; a flood is throttled, not "
                                           "swallowed", True, SCOUT_MOD),
        "max_age_days": k(INT, "patrol only looks at items newer than this "
                               "many days (0 = no cutoff); older rows are "
                               "skipped, not stored", True, SCOUT_MOD,
                         "days"),
        "reply_limit": k(INT, "how many replies to your own comments one "
                              "patrol reads", False, SCOUT_MOD),
        "replies": k(BOOL, "off = stop looking for replies to what you wrote",
                     True, SCOUT_MOD),
        "ignore_authors": k(LIST, "author names whose posts are skipped; "
                                  "changing this changes what gets seen",
                            True, SCOUT_MOD),
    },
    "gate": {
        "max_auto_len": k(INT, "a draft longer than this is never auto-sent; "
                               "it waits for you", True, GATE_MOD,
                          "characters"),
        "max_draft_len": k(INT, "a draft longer than this is refused outright",
                           True, GATE_MOD, "characters"),
        "hold_first_seen_author": k(BOOL, "first contact with a stranger waits "
                                          "for a human", True, GATE_MOD),
        "hold_notable_author": k(BOOL, "a public figure never gets an auto "
                                       "reply", True, GATE_MOD),
        "hold_watch_author": k(BOOL, "authors on the watch list wait for a "
                                     "human", True, GATE_MOD),
        "hold_sensitive_words": k(BOOL, "a sensitive-list word in the "
                                        "stranger's post or in our draft waits "
                                        "for a human (default off: hits are "
                                        "still reported, and an explicit "
                                        "[[rule]] on sensitive_word still "
                                        "holds)", True, GATE_MOD),
        "hold_container_risk": k(NAME, "containers at or above this risk level "
                                       "hold the draft", True, GATE_MOD,
                                 "", ("none", "normal", "high")),
        "allow_block_override": k(BOOL, "when the platform says this text cannot "
                                        "be sent as written — a push over its "
                                        "Big5 byte limit, a reply missing a "
                                        "board's required [類別] prefix — may a "
                                        "human still force that one send with "
                                        "`@PROG@ ok --force`? true = yes, and the "
                                        "override is written on the draft, quoted "
                                        "in the notification and mirrored into "
                                        "the log, so `@PROG@ trace d<id>` can show a "
                                        "fortnight later who overruled which "
                                        "rule; false = the site's rule is absolute "
                                        "here and even a human has to change the "
                                        "text. Guarded because it decides what may "
                                        "go out at all. Note what it cannot do: it "
                                        "does not create or remove a platform "
                                        "rule — those live in the pack, which is "
                                        "the only thing that knows them; this knob "
                                        "only says who gets the last word about "
                                        "one",
                                  True, GATE_MOD),
        "reply_window_h": k(FLOAT, "an event older than this expires: replying "
                                   "two days late is its own bot tell", True,
                            GATE_MOD, "hours"),
        "words_path": k(PATH, "the sensitive-word list; a hit always holds the "
                              "draft", True, GATE_MOD),
        "research_after_seen": k(INT, "after this many events by one author, "
                                      "open a research order", False,
                                 GATE_MOD),
    },
    "work": {
        "max_send_attempts": k(INT, "how many tries before a send is dropped; "
                                    "unverified sends go to needs_human "
                                    "instead of retrying", True, FLOW_MOD,
                               "attempts"),
        "stale_claim_h": k(FLOAT, "an order nobody touched for this long is "
                                  "reopened; housekeeping, not a risk", False,
                           FLOW_MOD, "hours"),
        "refusal_attempts": k(INT, "how many refusals before the 'I am an AI' "
                                   "ladder steps up", False, FLOW_MOD),
    },
    "digest": {
        "hour": k(INT, "what hour (in [tz]) the daily digest becomes due",
                  False, OBSERVE_MOD, "0-23"),
        "enabled": k(BOOL, "off = no daily digest", False, OBSERVE_MOD),
    },
    "notify": {
        "provider": k(NAME, "which notifier writes the pending rows; json "
                            "leaves delivery to the agent (which acks after "
                            "sending), stdout prints NOTIFY| lines, webhook "
                            "POSTs and acks itself on a 2xx",
                            False, NOTIFY_MOD, "",
                      ("json", "stdout", "webhook")),
        "max_per_min": k(INT, "notifier rate limit, not a send rate limit",
                         False, NOTIFY_MOD),
        "merge_after": k(INT, "after this many pending items the notification "
                              "merges into one", False, NOTIFY_MOD),
        "routes": k(LIST, "per-kind delivery routes ([[notify.routes]] "
                          "entries with kinds=[...] plus format/url_env/"
                          "token_env/...); splits action-required items "
                          "from operational chatter", False, NOTIFY_MOD),
    },
    "consent": {
        "require": k(BOOL, "off = this deployment opts out of the consent "
                           "ledger entirely (only set this if you mean it: "
                           "until you grant, nothing is really sent)", True,
                     CONSENT_MOD),
        "recheck_guarded": k(BOOL, "off = one grant covers later changes to "
                                   "guarded knobs; on = every change to caps, "
                                   "window, bindings or scope needs a fresh "
                                   "grant", True, CONSENT_MOD),
    },
    "retention": {
        "events_days": k(DAYS, "how long the raw scraped payload of an event "
                               "is kept; the skeleton row (who, what, when) "
                               "stays forever so trace still works. 0 = keep "
                               "forever", False, STATE_MOD, "days"),
        "drafts_days": k(DAYS, "how long settled drafts and their gate reasons "
                               "are kept. 0 = keep forever", False, STATE_MOD,
                         "days"),
        "audit_days": k(DAYS, "how much of state/audit.jsonl and work.jsonl to "
                              "keep. 0 = keep forever", False, STATE_MOD,
                        "days"),
        "max_db_mb": k(MB, "if the database grows past this, the next round "
                           "prunes harder and says so in `@PROG@ status`. 0 = "
                           "never prune by size (the file only grows); set it "
                           "high to keep the history and accept the disk",
                      False, STATE_MOD, "MiB"),
    },
    "briefing": {
        "enabled": k(BOOL, "on = each round may refresh the operator's "
                           "[[briefing.source]] feeds and drafts get the "
                           "background block; off = nothing is fetched and the "
                           "prompt says so", False, BRIEFING_MOD),
        "source": k(LIST, "the [[briefing.source]] array of tables (name, "
                          "kind, url/path, weight). Hand-edited in "
                          "config.toml: `config set` refuses it because one "
                          "comma-separated value cannot express one source's "
                          "fields", False, BRIEFING_MOD),
        "refresh_every_s": k(SECONDS, "minimum seconds between attempts on "
                                      "one source; 0 = try every round (a "
                                      "`@PROG@ watch` loop then sets the pace, "
                                      "which is rarely what you want)",
                             False, BRIEFING_MOD, "seconds"),
        "ttl_s": k(SECONDS, "how old an item may be and still appear in the "
                            "draft prompt; 0 = collect but never show", False,
                   BRIEFING_MOD, "seconds"),
        "max_items": k(INT, "at most this many items in one prompt block",
                       False, BRIEFING_MOD, "items"),
        "max_chars": k(INT, "length cap for the whole prompt block; 0 = no "
                            "cap (not recommended: it is paid for on every "
                            "gen order)", False, BRIEFING_MOD, "characters"),
        "timeout_s": k(SECONDS, "one HTTP GET's timeout; a slow source is "
                                "reported, not waited on forever", False,
                       BRIEFING_MOD, "seconds"),
        "keep_s": k(SECONDS, "how long a stored item survives after it was "
                             "last seen; 0 = keep forever", False,
                   BRIEFING_MOD, "seconds"),
    },
    "research": {
        "enabled": k(BOOL, "on = `research run` may use the shared queue and "
                           "the declared endpoints; off = asking is refused "
                           "and nothing is searched", False, RESEARCH_MOD),
        "endpoint": k(LIST, "the [[research.endpoint]] array of tables (name, "
                            "kind, url with {q}, optional token_env and JSON "
                            "field paths). Hand-edited in config.toml: "
                            "`config set` refuses it", False, RESEARCH_MOD),
        "endpoints": k(LIST, "which declared endpoints to try, in order; "
                             "empty = all of them, in declaration order",
                       False, RESEARCH_MOD),
        "gap_s": k(SECONDS, "minimum seconds between two searches on this "
                            "machine (the queue is shared, so the gap is "
                            "too); 0 = no gap", False, RESEARCH_MOD, "seconds"),
        "timeout_s": k(SECONDS, "one search request's timeout", False,
                       RESEARCH_MOD, "seconds"),
        "max_results": k(INT, "at most this many results stored per order",
                         False, RESEARCH_MOD, "results"),
    },
    "wind": {
        "enabled": k(BOOL, "on = each round may re-count the stored rows for "
                           "the declared [[wind.symbol]] list and open a "
                           "`wind` work order when a symbol's discussion "
                           "heats up against its own baseline; off = nothing "
                           "is counted and no order opens. Counts only — "
                           "wind never sends", False, WIND_MOD),
        "symbol": k(LIST, "the [[wind.symbol]] array of tables (symbol, "
                          "aliases). Hand-edited in config.toml: one row's "
                          "alias list is not expressible in `config set`. "
                          "The tool matches these strings and nothing else — "
                          "deciding whether a name in a post means the "
                          "ticker is the wind order's question", False,
                    WIND_MOD),
        "refresh_every_s": k(SECONDS, "minimum seconds between two scans of "
                                      "the stored rows; 0 = scan every round",
                             False, WIND_MOD, "seconds"),
        "lookback_days": k(INT, "how many days back one scan re-counts "
                                "events for (recent days are recomputed as "
                                "late rows arrive; older days are read from "
                                "the stored observations)", False, WIND_MOD,
                          "days"),
        "baseline_days": k(INT, "days of stored daily counts a symbol's "
                                "today is compared against; a symbol with "
                                "no history is reported without a baseline, "
                                "never flagged", False, WIND_MOD, "days"),
        "min_events": k(INT, "a symbol needs at least this many matched "
                             "posts+comments today before it may be called "
                             "rising (a 100%-ratio from 1 post to 2 posts is "
                             "noise)", False, WIND_MOD, "events"),
        "min_ratio": k(FLOAT, "today's count must reach this multiple of "
                              "(baseline mean + 1) to be called rising",
                       False, WIND_MOD),
        "max_samples": k(INT, "how many example event ids per symbol ride in "
                              "the order payload (`@PROG@ trace e<id>` reads "
                              "them)", False, WIND_MOD, "events"),
    },
    "read": {p: k(PROVIDER, "which provider reads this purpose; no silent "
                            "fallback — if it cannot do the purpose, doctor "
                            "goes red", True, READERS_MOD)
              for p in ("feed", "comments", "replies", "profile", "default")},
    "write": dict(
        {p: k(PROVIDER, "which provider performs this action; a purpose it "
                        "cannot serve is an error, not a shrug", True,
              "soc/core/writers.py, soc/core/pacer.py")
         for p in ("comment", "reply", "post", "react", "default")},
        **{"no_send": k(BOOL, "the tool-wide dry run: patrol, gate, queue and "
                              "pace exactly as configured, but nothing is "
                              "sent. This is the first-week switch, and it "
                              "is also what you get for free until `@PROG@ "
                              "consent grant`", True, "soc/core/writers.py")}),
}

# config keys of [write] that are action *kinds* (legacy per-kind overrides)
KIND_KEYS = ("page_comment", "group_comment", "reply_comment", "group_post",
             "page_post")
# [read_budget] is written with friendlier alias names
BUDGET_ALIAS_KEYS = sorted(READ_ALIAS)

TOP_DEFAULTS = {"identity": "personal-1", "tz": "Asia/Taipei",
                "locale": "zh-TW"}

# the legal top-level keys of config.toml; anything else is a typo.
#
# `| set(REGISTRY_ONLY_SECTIONS)` is not decoration: a section can be documented
# in the registry, accepted by `config set`, snapshotted by consent, and still be
# called a typo by THIS list — four lists that must independently agree is how
# bugs get born in a repo like this one (the read-budget aliases and the `no_send`
# string both trace back to it). A section that the knob registry knows about is
# therefore legal in the file by the same decision, and
# tests/test_platform_packs.py asserts it end to end for [platform]: a declared
# `[platform] id` must report no config problem at all.
CORE_TOP_LEVEL = set(TOP_DEFAULTS) | {"read", "write", "providers", "account",
                                      "limits", "read_budget", "scout", "gate",
                                      "notify", "digest", "work", "rule",
                                      "consent", "retention", "selectors",
                                      "output"} \
    | set(REGISTRY_ONLY_SECTIONS) \
    | set(TABLE)
    # `| set(TABLE)` is the anti-drift move ③ established for `[platform]`: a
    # section the registry documents must never be reported as a top-level typo,
    # and the last time this list was maintained by hand, the section that was
    # left out was the one being added.


def legal_top_level_sections():
    """What may appear at the top of a config file: the core's sections, plus
    whatever section the pack registry currently knows about.

    Not a constant, and that is the point. A pack section is only knowable after
    the registry has been read, and ⑥'s whole promise is that a third-party pack
    adds a knob without this file being edited — a frozen list would make
    `[ptt] min_push_gap_s = 45` a top-level typo, which is a complaint about a
    setting that works. `tests/test_pack_knobs.py` writes a pack section into a
    real config file and demands `config_problems` stay empty.
    """
    return set(CORE_TOP_LEVEL) | _all_pack_sections()

# state-side things the consent hash must cover, but which are not config keys
STATE_KEYS = {"state.scope": "which containers the send guard will act on",
              "state.persona": "who the tool writes as",
              "state.goal": "what that persona is trying to achieve",
              "state.identity_kind": "browser profile or Page token"}


# --------------------------------------------------------------- defaults
def default_of(section, key):
    """Resolve a default from the shipped tables (never duplicated here)."""
    if section == "top":
        return TOP_DEFAULTS.get(key, "")
    if section == "limits":
        for f in dc_fields(Limits):
            if f.name == key:
                if f.default is MISSING and f.default_factory is not None:
                    # a mutable default (the send_caps table) lives in a
                    # factory; reading .default would hand back the MISSING
                    # sentinel and `explain` would show a knob with no default
                    return f.default_factory()
                return f.default
        return None
    if section == "read_budget":
        return DEFAULT_READ.get(READ_ALIAS.get(key, key))
    if section == "briefing" and key == "source":
        # the array of tables itself; `current()` reports the parsed sources
        return []
    if section == "research" and key == "endpoint":
        # the array of tables itself; `current()` reports the parsed endpoints
        return []
    for sect, table in (("scout", DEFAULT_SCOUT), ("gate", DEFAULT_GATE),
                        ("output", DEFAULT_OUTPUT),
                        ("notify", DEFAULT_NOTIFY), ("digest", DEFAULT_DIGEST),
                        ("work", DEFAULT_WORK), ("consent", DEFAULT_CONSENT),
                        ("briefing", DEFAULT_BRIEFING),
                        ("research", DEFAULT_RESEARCH),
                        ("wind", DEFAULT_WIND),
                        ("retention", DEFAULT_RETENTION)):
        if sect == section and key in table:
            return table[key]
    if section == "platform":
        # the default is the legacy platform, and it lives in the pack registry
        # rather than in a shipped table, so `explain` reads it from there.
        # `account_mode` defaults to A on purpose: an unset value is the
        # shipped behaviour (a separate read profile), not "no decision made",
        # and `Config.account_mode` starts at the same value.
        return {"id": packs.DEFAULT_ID,
                "account_mode": account_mode.DEFAULT_MODE}.get(key, "")
    if section == "read":
        return {"feed": "browser", "comments": "browser", "replies": "browser",
                "profile": "browser", "default": ""}.get(key, "")
    if section == "write":
        return {"comment": "", "reply": "", "post": "", "react": "",
                "default": ""}.get(key, "")
    entry = _pack_entry(section, key)
    if entry is not None:
        # ⑥: the pack's own number. The core cannot know what a push gap or a
        # board-prefix rule should be on a platform it has not met, and inventing
        # one is ④'s complaint about text limits applied to dials — a default the
        # core made up is a value nobody agreed to, and it lands in the consent
        # fingerprint the moment the pack marks the knob guarded.
        return entry.get("default")
    return None


# ------------------------------------------------------------------ lookup
def allowed(section):
    """Every legal key in a section: the documented ones plus the shipped
    defaults (so a knob exists but is undocumented rather than invisible)."""
    if is_pack_section(section):
        # ⑥: for a pack section the pack's own table is the list. The core has no
        # idea what PTT's dials are called, and a fallback that said "no keys" is
        # the exact bug ⑤ found in `[output]` — the door that answers "this key
        # does not exist" about a key the build documents, validates and snapshots.
        return sorted(_pack_row(section))
    if section in REGISTRY_ONLY_SECTIONS:
        return sorted(TABLE[section])
    if section == "top":
        return sorted(TOP_DEFAULTS)
    if section == "limits":
        return sorted(f.name for f in dc_fields(Limits))
    if section == "read_budget":
        return BUDGET_ALIAS_KEYS
    if section in ("read", "write"):
        return sorted(TABLE[section]) + list(KIND_KEYS)
    table = {"scout": DEFAULT_SCOUT, "gate": DEFAULT_GATE,
             "output": DEFAULT_OUTPUT,
             "notify": DEFAULT_NOTIFY, "digest": DEFAULT_DIGEST,
             "work": DEFAULT_WORK, "consent": DEFAULT_CONSENT,
             "briefing": DEFAULT_BRIEFING, "research": DEFAULT_RESEARCH,
             "wind": DEFAULT_WIND,
             "retention": DEFAULT_RETENTION}.get(section)
    if table is None:
        # A section the registry documents but which has no shipped default table,
        # because its values live on the loaded Config rather than in a DEFAULT
        # dict — `[platform]` and `[output]`. For those the registry *is* the list.
        # The fifth list is how ③'s `[platform]` bug happened again the moment
        # `[output]` was added: `allowed()` came back empty, and `find_path` then
        # told an operator that a knob their own build documents, validates in
        # `coerce`, snapshots for consent and reports in `status` does not exist —
        # `config explain output.dialect` answering "[output] has no key 'dialect'"
        # is the whole failure mode of keeping one fact in four places, and
        # tests/test_core_result.py now walks every documented key through every
        # door rather than trusting the list to be maintained by hand.
        return sorted(TABLE.get(section, {}))
    return sorted(set(TABLE.get(section, {})) | set(table))


def describe(section, key):
    """Entry for one key, with its default and whether it is documented."""
    entry = _entry(section, key)
    if entry is None and key not in allowed(section):
        return None
    if entry is None:
        entry = k(STR, "UNDOCUMENTED: this key is legal but the registry has "
                       "no explanation for it yet — say so before you rely "
                       "on it", False, "?")
        entry["undocumented"] = True
    out = dict(entry)
    out["section"], out["key"] = section, key
    out["default"] = default_of(section, key)
    if out["default"] is None and out["type"] == INT:
        out["default"] = 0
    if is_pack_section(section):
        # ⑥: whose dial this is, and whether this deployment is on that platform.
        # A knob's explanation is written by a pack, so the reader has to be told
        # which pack — otherwise `[fake] require_board_prefix` explained on a
        # Facebook deployment reads like advice about the thing in front of them.
        owner = _active_owner(section)
        active_pid = _safe_pack_id()
        out["pack"] = owner
        out["active"] = bool(owner) and owner == active_pid
        if not out["active"]:
            out["note"] = (
                f"this dial belongs to the {owner!r} platform pack and this "
                f"deployment is on {active_pid or 'no loadable platform'}: the "
                f"value below is the pack's default, and nothing reads it here "
                f"until `[platform] id` says {owner!r}")
    return out


def key_path(section, key):
    """How the key is written on the command line."""
    return key if section == "top" else f"{section}.{key}"


def find_path(path):
    """'limits.median_gap_s' / 'tz' / 'read.feed' -> (section, key).

    Raises ValueError with a suggestion, because the most common operator
    error is a typo, and today a typo is a setting that does nothing."""
    parts = str(path).split(".")
    if len(parts) == 1:
        section, key = ("top", parts[0])
    elif len(parts) == 2:
        section, key = parts[0], parts[1]
    elif len(parts) == 3 and parts[0] == "providers":
        return "providers", f"{parts[1]}.{parts[2]}"
    else:
        raise ValueError(f"cannot read a config key from {path!r}: expected "
                         "section.key (e.g. limits.daily_comment_cap), a bare "
                         "top-level key (tz), or providers.<name>.<option>")
    section = section.lower()
    sections = sorted(_known_sections() | {"consent", "retention",
                                            "read_budget", "limits"})
    if section not in sections:
        near = difflib.get_close_matches(parts[0], sections, cutoff=0.6)
        raise ValueError(f"no config section {parts[0]!r}. sections: "
                         f"{', '.join(sections)}"
                         + (f" — did you mean {near[0]}?" if near else ""))
    if key not in allowed(section):
        near = difflib.get_close_matches(key, allowed(section), cutoff=0.6)
        raise ValueError(
            f"[{section}] has no key {key!r}. known keys: "
            f"{', '.join(allowed(section))}"
            + (f" — did you mean {key_path(section, near[0])}?" if near
               else ""))
    return section, key


# ---------------------------------------------------------------- current
def current(cfg, section, key):
    """The effective value, whether or not it was written down."""
    if section == "top":
        return {"identity": cfg.identity, "tz": cfg.tz,
                "locale": cfg.locale}.get(key, "")
    if section == "limits":
        return getattr(cfg.limits, key, None) if cfg.limits else None
    if section == "read_budget":
        return cfg.read_limits.get(READ_ALIAS.get(key, key))
    if section == "briefing" and key == "source":
        # `config explain briefing.source` shows the sources that were parsed,
        # not None: the key exists, its shape is an array of tables, and the
        # registry is the only place that can say so.
        return list(getattr(cfg, "briefing_sources", []) or [])
    if section == "research" and key == "endpoint":
        # same shape, same reason: the parsed endpoints, not None.
        return list(getattr(cfg, "research_endpoints", []) or [])
    if section == "platform":
        # which pack this deployment talks to. The value lives on the loaded
        # config (it is also what `packs.bind` reads), not in a DEFAULT table,
        # so an unknown section falling through to `None` here would have put a
        # `None` in the consent snapshot: `explain` promises a re-agreement on
        # every guarded knob, and a snapshot nobody can compare is how that
        # promise stops being enforced.
        if key == "account_mode":
            return str(getattr(cfg, "account_mode", "")
                       or account_mode.DEFAULT_MODE)
        return str(getattr(cfg, "platform", "") or packs.DEFAULT_ID)
    if section == "output":
        # consent snapshots every knob, guarded or not, and `config show` prints
        # this value; a fall-through to None here would have made an unset voice
        # print as null and a set one as a string, which is two shapes for one
        # knob. (The consent re-ask rule keeps it out of the guarded set: this
        # changes how an answer is worded, not whether something goes out.)
        return str((getattr(cfg, "output", None) or {}).get("dialect", ""))
    if is_pack_section(section):
        # ⑥: read the pack's values through the one function that types and
        # defaults them, so `explain`, `config show`, the consent snapshot and the
        # pack itself all look at the same number. A pack that read `cfg.raw` by
        # hand would see the string "45" here while `explain` showed the integer.
        return packs.knob_values(_active_owner(section)).get(key)
    if section == "read":
        return cfg.read.get(key, "")
    if section == "write":
        if key == "no_send":
            return bool(getattr(cfg, "no_send", False))
        return cfg.write.get(key, "")
    if section in ("scout", "gate", "notify", "digest", "work", "consent",
                   "retention"):
        table = getattr(cfg, section, None) or {}
        return table.get(key, default_of(section, key))
    if section == "providers":
        name, _, opt = key.partition(".")
        return cfg.provider_opts(name).get(opt)
    # Any other registry section whose values live in a dict on Config. This
    # used to be a hand-maintained tuple, and `[briefing]` promptly became the
    # sixth list that forgot itself: `config explain briefing.ttl_s` printed
    # `current: None` while the file said 21600. A section that is in TABLE and
    # has a dict on Config is enough; no second list.
    table = getattr(cfg, section, None)
    if isinstance(table, dict):
        return table.get(key, default_of(section, key))
    return None


def layer(cfg, section, key):
    """Which file a value came from: local.toml, config.toml, or the built-in
    default. `facebook config show` prints this, which is what makes an effective
    setting traceable instead of a guess."""
    def hit(table, sect, name):
        # `table` is one LAYER's parsed table (local.toml or config.toml), not
        # the merged view: the first version of this read `cfg.raw[table]` and
        # ignored the layer argument, so every value that lived only in
        # config.toml was reported as if local.toml had supplied it, and
        # `facebook config explain` sent people to the wrong file.
        row = (table or {}).get(sect) or {}
        return name in row

    if section == "top":
        for src, table in (("local.toml", cfg.raw_local),
                           ("config.toml", cfg.raw_base)):
            if key in table:
                return src
        return "default"
    if section == "providers":
        name, _, opt = key.partition(".")
        for src, table in (("local.toml", cfg.raw_local),
                           ("config.toml", cfg.raw_base)):
            row = ((table.get("providers") or {}).get(name) or {})
            if opt in row:
                return src
        return "default"
    canon = READ_ALIAS.get(key, key) if section == "read_budget" else key
    for src, table in (("local.toml", cfg.raw_local),
                       ("config.toml", cfg.raw_base)):
        if hit(table, section, canon):
            return src
    # a per-kind write key may be covered by the purpose row instead
    if section == "write":
        from .providers.base import WRITE_PURPOSE
        purpose = WRITE_PURPOSE.get(key, key)
        if purpose != key and key not in (cfg.write or {}):
            return layer(cfg, "write", purpose)
    return "default"


def source_path(cfg, section, key):
    src = layer(cfg, section, key)
    return str(cfg.paths.local_config if src == "local.toml"
               else cfg.paths.config if src == "config.toml"
               else "(built-in default)")


# ----------------------------------------------------------------- coerce
def coerce(cfg, section, key, text):
    """Turn a command-line string into the typed value, loudly."""
    entry = describe(section, key) or k(STR, "", False, "?")
    want, raw = entry["type"], str(text).strip()
    if section == "briefing" and key == "source":
        raise ValueError(
            "briefing.source is an array of tables ([[briefing.source]]); "
            "edit config/config.toml by hand — a comma-separated value cannot "
            "express one source's name/kind/url/weight")
    if section == "research" and key == "endpoint":
        raise ValueError(
            "research.endpoint is an array of tables ([[research.endpoint]]); "
            "edit config/config.toml by hand — a comma-separated value cannot "
            "express one endpoint's name/kind/url")
    if entry.get("choices"):
        # a `choices` list that is only displayed is a documented dial nobody
        # watches: `out_of_window_action = "sleep"` would otherwise be written
        # into local.toml and then kill every round at window construction.
        want_value = _choice_or_refuse(entry, key, raw)
        return want_value
    if want == BOOL:
        low = raw.lower()
        if low in ("true", "1", "yes", "on", "y"):
            return True
        if low in ("false", "0", "no", "off", "n"):
            return False
        raise ValueError(f"{key!r} is a switch: say true/false, not {raw!r}")
    if want in (INT, DAYS):
        try:
            v = int(raw)
        except ValueError:
            raise ValueError(f"{key!r} wants a whole number, got {raw!r}")
        if key == "hour" and not 0 <= v <= 23:
            raise ValueError("digest hour must be 0-23 (it obeys [tz])")
        if key.endswith(("_days",)) and v < 0:
            raise ValueError(f"{key}: 0 means keep forever, negative means "
                             "nothing")
        if want == DAYS and v < 0:
            raise ValueError(f"{key}: 0 means keep forever, negative means "
                             "nothing")
        return v
    if want == FLOAT:
        try:
            return float(raw)
        except ValueError:
            raise ValueError(f"{key!r} wants a number, got {raw!r}")
    if want in (SECONDS, MB):
        unit = f" of {entry['unit']}" if entry["unit"] else ""
        try:
            v = float(raw)
        except ValueError:
            quoted = raw[:1] in ("'", '"')
            raise ValueError(
                f"{key!r} wants a number{unit}, got {raw!r}"
                + (" — a quoted number is text to the pacer, not a number"
                   if quoted else ""))
        if v < 0:
            raise ValueError(f"{key} must be 0 or more (0 = "
                            f"{'never prune by size' if want == MB else 'no wait'}"
                            f")")
        return v
    if want == HOURS:
        if not _HOURS_RE.match(raw):
            raise ValueError(f"{key!r} wants HH:MM-HH:MM, got {raw!r}")
        return raw
    if want == RANGE:
        from .util import parse_range
        lo, hi = parse_range(raw, default=(None, None))
        if lo is None:
            raise ValueError(f"{key!r} wants a range like '20-75', got "
                             f"{raw!r}")
        return raw
    if want == TZ:
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(raw)
        except Exception:
            raise ValueError(f"{raw!r} is not a timezone I can load. This is "
                             "the one typo that used to pass silently: a bad "
                             "[tz] falls back to the host clock, so the daily "
                             "cap and the send window disagree about what day "
                             "it is")
        return raw
    if want == LIST:
        return [p.strip() for p in raw.split(",") if p.strip()]
    if want == MAP:
        # `post=3,mail=5` (or `{ post = 3, mail = 5 }` pasted from the file).
        # Refusing junk here is the point: a string landing in local.toml
        # would look like a cap the pacer silently never applied.
        body = raw.strip().strip("{}")
        if body.lower() in ("", "none", "off", "0", "{}"):   # empty = one cap
            return {}
        out = {}
        for part in re.split(r"[,;\s]+", body):
            if not part:
                continue
            name, sep, value = part.partition("=")
            if not sep:
                raise ValueError(
                    f"{key!r} wants kind=count pairs like 'post=3,mail=5' "
                    f"(optionally a 'total=N'), got {raw!r} — a bare word is "
                    f"not a cap")
            kind = name.strip()
            if not kind or "." in kind or " " in kind:
                raise ValueError(f"{key!r} got kind {name!r}: kind names are "
                                 f"what the pack publishes, no dots or spaces")
            try:
                n = int(value.strip())
            except ValueError:
                raise ValueError(f"{key!r}: {kind}={value!r} is not a whole "
                                 f"number of sends per day")
            if n <= 0:
                raise ValueError(
                    f"{key!r}: {kind}={n} — a cap of 0 means 'never do this "
                    f"kind', which is what leaving that [write] purpose "
                    f"unbound is for")
            out[kind] = n
        return out
    if want == PACK:
        # refuse a platform this build cannot load, and refuse it by resolving
        # the manifest now: an id that names a pack which imports broken, or
        # that is missing `container_key`, is the same class of mistake as a
        # misspelt provider — better stopped at set time than discovered when a
        # reply is half-written
        pid = raw.strip().lower()
        table = packs.known()
        if pid not in table:
            raise ValueError(
                f"{raw!r} is not a platform this build can load. known "
                f"platforms: {', '.join(sorted(table)) or '(none)'} — "
                f"falling back to the platform that happens to work is how a "
                f"reply lands on the wrong site, so nothing here guesses")
        try:
            packs.resolve(pid)
        except packs.PackError as e:
            raise ValueError(str(e)) from e
        return pid
    if want == PROVIDER:
        kind = "read" if section == "read" else "write"
        if raw not in providers.names(kind):
            raise ValueError(
                f"{raw!r} is not a {kind} provider I can load. registered "
                f"for {kind}: {', '.join(providers.names(kind))} — a typo "
                f"here used to surface only at round time; better to refuse "
                f"it now")
        return raw
    if want in (NAME, PATH, STR, DAYS, MB, SECONDS):
        return raw
    return raw


def _choice_or_refuse(entry, key, raw):
    """Accept a listed value, be forgiving about case, and refuse anything
    else with the list in front of the reader's eyes."""
    choices = list(entry.get("choices") or ())
    if raw in choices:
        return raw
    for c in choices:
        if str(c).lower() == raw.lower():
            return c
    raise ValueError(
        f"{key!r} must be one of {_choice_text(entry)}, got "
        f"{raw!r}" + (f" — {entry['why']}" if entry.get("why") else ""))


def _choice_text(entry):
    """Render a choice list once, the same way for both places that refuse.

    An empty choice means "unset, follow whatever the pack says" and would
    otherwise print as nothing before a pipe — `must be one of |facebook|ptt|core`,
    which reads like a broken sentence rather than like a legal fourth answer.
    """
    return "|".join("''" if c == "" else str(c)
                    for c in (entry.get("choices") or ()))


# ----------------------------------------------------------------- guard
def is_guarded(section, key):
    entry = _entry(section, key)
    if entry is None:
        return False
    return bool(entry["guarded"])


def guarded_keys():
    """[(section, key)] for every knob whose change must be re-agreed.

    Includes the knobs a pack declares, which is ⑥'s point: only the platform
    knows which of its own dials change what gets sent. Marking one guarded
    moves it into `consent.snapshot()` through this function, so the re-ask, the
    diff screen and the revoke path are the same machinery the core's guarded
    knobs use, not a second consent system with its own rules.
    """
    out = []
    for section, rows in TABLE.items():
        for key, entry in rows.items():
            if entry["guarded"]:
                out.append((section, key))
    for section in pack_sections():
        for key, entry in _pack_row(section).items():
            if entry.get("guarded"):
                out.append((section, key))
    return sorted(set(out))


def snapshot(cfg):
    """Everything the consent hash covers on the config side.

    Deliberately narrow: only things that change what the tool *does*, or
    when it may do it. `digest.hour` and `notify.merge_after` are excluded on
    purpose — nagging someone to re-consent because a report moved an hour is
    how people start granting blindly, which is worse than no gate at all.
    """
    out = {}
    for section, key in guarded_keys():
        out[key_path(section, key)] = current(cfg, section, key)
    # per-action-kind write bindings are derived, but they are what actually
    # gets sent, so cover them through the purpose row they inherit from
    from .providers.base import KINDS_WRITE, WRITE_PURPOSE
    for kind in KINDS_WRITE:
        out[f"kind.{kind}"] = cfg.write_provider(kind)
    out["account.identity"] = dict(cfg.identity_cfg() or {})
    return out


# -------------------------------------------------------------- validation
def provider_opt_keys(cfg, name):
    """Option keys a built-in provider is known to read; third-party
    providers may define their own, so an unknown key there is a warning."""
    # derived from what the provider modules actually call opts.get() on: an
    # invented list here is worse than none, because it shouts at settings
    # that work. profile_dir/headless/channel/locale are deliberately absent:
    # those belong to the [[account]] row, not to the provider.
    KNOWN = {
        "browser": {"scrolls", "more_rounds", "notifications_url"},
        "api": {"version", "target", "dry_run", "app_id"},
        "fake": {"events", "events_file", "comments", "replies", "profiles",
                 "fail", "fail_read", "unverified"},
        "file_import": {"file", "encoding", "feed", "comments", "replies",
                        "profile"},
    }
    # core plumbing a provider may receive without the operator writing it
    plumbing = {"identity_cfg", "_identity_cfg", "identity"}
    return KNOWN.get(name, set()) | plumbing


def value_problem(want, value, entry=None, section=""):
    """Is this value the right shape for this *type*? The check `_value_problem`
    performs, spelled by type name so `packs._knob_law` can ask the same question
    about a knob that is not on the core's table at all.

    One implementation, two spellings. `_value_problem` looks the entry up from
    the registry and delegates here; the alternative was two copies of "what
    counts as a number", which is how a knob ends up accepted by `config set` and
    refused by `doctor` — the disagreement this repo keeps paying to remove, now
    applied to its own validation code. `section` is carried only because
    `[read] feed` and `[write] comment` validate against different provider
    registries; nothing else here reads it.
    """
    entry = entry if isinstance(entry, dict) else {}
    want = str(want or entry.get("type") or "")
    if entry.get("choices") and not isinstance(value, (bool, int, float, dict,
                                                      list)):
        # an existing config.toml can hold a value the registry never listed;
        # doctor/status must name it instead of letting it break a round
        if str(value) not in [str(c) for c in entry["choices"]]:
            return (f"must be one of "
                    f"{_choice_text(entry)}, got "
                    f"{value!r}")
        return None
    if want == PROVIDER:
        kind = "read" if section == "read" else "write"
        if value not in providers.names(kind):
            return (f"{value!r} is not a {kind} provider (registered: "
                    f"{', '.join(providers.names(kind))})")
    if want == PACK and str(value).strip().lower() not in packs.known():
        # a value already written down in some layer: `[platform] id` selecting
        # nothing means every container key in the scope table stops matching,
        # which reads as "the tool went quiet", not as "one dial is off"
        return (f"names no platform this build can load: {value!r}. known: "
                f"{', '.join(sorted(packs.known())) or '(none)'} — fix it with "
                f"`@PROG@ config set platform id <one of those>`")
    is_bool = isinstance(value, bool)
    if want == BOOL:
        return None if is_bool else f"is a switch: write true or false, not {value!r}"
    if want in (INT, DAYS, SECONDS, MB):
        if is_bool:
            return f"wants a number, not the switch {value!r}"
        if not isinstance(value, (int, float)):
            return (f"wants a number" + (f" of {entry['unit']}"
                                         if entry["unit"] else "") +
                    f", got {value!r}" + (" — a quoted number is text, not a "
                                          "number" if isinstance(value, str)
                                          else ""))
        if want in (INT, DAYS) and not float(value).is_integer():
            return f"wants a whole number, got {value!r}"
        if want == DAYS and value < 0:
            return "must be 0 or more (0 = keep forever)"
        if want in (SECONDS, MB) and value < 0:
            return "must be 0 or more"
        return None
    if want == FLOAT:
        if is_bool or not isinstance(value, (int, float)):
            return f"wants a number, got {value!r}"
        return None
    if want == LIST:
        if not isinstance(value, list):
            return f"wants a list of names, got {value!r}"
        ghosts = [v for v in value if not isinstance(v, str)]
        if ghosts:
            return f"wants names (text), but the list holds {ghosts}"
        return None
    if want == MAP:
        # the per-kind cap table: the core cannot check kind *names* (packs
        # declare those), but it can refuse the shapes that would otherwise
        # load cleanly and then do nothing at all
        if not isinstance(value, dict):
            return (f"wants a table of kind = count "
                    f"(e.g. [limits.send_caps] post = 3), got {value!r}"
                    + (" — a quoted number is text, not a cap"
                       if isinstance(value, str) else ""))
        junk = {}
        for name, n in value.items():
            kind = str(name).strip()
            if not kind or "." in kind or " " in kind:
                return (f"key {name!r} is not an action kind: no dots, no "
                        f"spaces (kinds are the words the pack publishes)")
            if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
                junk[name] = n
        if junk:
            return ("values must be whole numbers >= 1 (0 means 'never do "
                    f"that kind', which is what leaving that [write] purpose "
                    f"unbound is for), got {junk}")
        return None
    if not isinstance(value, str):
        return f"wants text, got {value!r}"
    if want == HOURS and not _HOURS_RE.match(value):
        return f"wants HH:MM-HH:MM, got {value!r}"
    if want == RANGE:
        from .util import parse_range
        if parse_range(value, default=(None, None))[0] is None:
            return f"wants a range like '20-75', got {value!r}"
    if want == TZ:
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(value)
        except Exception:
            return (f"{value!r} is not a timezone the tool can load. A bad [tz] "
                    f"used to pass silently: the daily cap and the send "
                    f"window then obey the host clock, not the one you "
                    f"configured")
    if want == LIST:
        return None
    return None




def _value_problem(section, key, value):
    """The registry's question, spelled with a section and a key."""
    entry = _entry(section, key)
    if entry is None:
        return None
    return value_problem(entry["type"], value, entry, section=section)


def problems(cfg):
    """Unknown keys, wrong-typed values, and provider option keys that are
    probably typos. Returns (problems, warnings): the first stops a send, the
    second is worth reading out loud."""
    from . import packs as _packs       # late: the registry reads entry points,
    # and a pack can only be resolved while the process can see them (the same
    # lateness config.py uses for the identical reason)
    bad, warns = [], []
    legal = legal_top_level_sections()
    unknown = sorted(k for k in cfg.raw if k not in legal)
    if unknown:
        hints = []
        for key in unknown:
            near = difflib.get_close_matches(key, sorted(legal),
                                             cutoff=0.6)
            hints.append(f"{key}" + (f" (did you mean {near[0]}?)" if near
                                     else ""))
        bad.append(f"top-level key(s) {', '.join(hints)} — the core has no such "
                   f"setting, so this is a line that silently does nothing "
                   f"(legal top level: {', '.join(sorted(legal))})")
    # values a person actually wrote down: the defaults are sane by
    # construction, so checking them would only invent complaints
    written = {"top": {k: v for k, v in cfg.raw.items()
                       if k in TOP_DEFAULTS},
               "read": cfg.raw.get("read") or {},
               "write": cfg.raw.get("write") or {},
               "limits": cfg.raw.get("limits") or {},
               "read_budget": cfg.raw.get("read_budget") or {}}
    for sect in ("scout", "gate", "notify", "digest", "work", "consent",
                 "retention"):
        written[sect] = cfg.raw.get(sect) or {}
    # M0.2 ⑤: every remaining section the registry documents, derived from the
    # registry instead of listed here. `output` is the section that would have
    # been missed — a written `[output] dialect = "quack"` would have loaded, been
    # legal-looking, and been checked by nobody until a print crashed, which is
    # the same class of drift ③ found three times.
    for sect in set(TABLE) - {"top", "read", "write", "limits",
                              "read_budget", "scout", "gate", "notify",
                              "digest", "work", "consent", "retention"}:
        written[sect] = cfg.raw.get(sect) or {}
    # sections whose defaults live in code rather than in a shipped table (so
    # far: [platform], the dial that picks the platform pack). Without this row
    # the section is legal, its knobs are documented, `config set` accepts it,
    # consent snapshots it — and a misspelt platform inside it is checked by
    # nobody, which is the same class of drift as the TOP_LEVEL list above.
    for sect in REGISTRY_ONLY_SECTIONS:
        written[sect] = cfg.raw.get(sect) or {}
    # M0.2 ⑥: a platform pack's own section. Without this row the file loads, the
    # knob works, and a typo inside it is checked by nobody — the same drift ③
    # found for `[platform]` and ⑤ for `[output]`. Sections belonging to a pack
    # this deployment is *not* using are included too, because `[ptt]
    # min_push_gap_s = 45` under `[platform] id = facebook` is a line that does
    # nothing, and an operator who writes it deserves to be told that rather than
    # to wonder why the platform seems to ignore its own dial.
    for sect in _all_pack_sections():
        written[sect] = cfg.raw.get(sect) or {}
    # M1-d: the names a platform may bind are its pack's answer, and this
    # advisory has to use the SAME answer the load-time law uses (config.py,
    # which unions its own core names with packs.bind_names). The vocabulary
    # drifted precisely because each place kept its own copy: the pack half is
    # now computed by one function in one place, while each layer's own core
    # names stay where they live — the pack answer is the part that changes per
    # platform, so that is the part that must not be duplicated.
    pack_names = _packs.bind_names(cfg.platform)
    for sect, row in written.items():
        legal = set(allowed(sect))
        if sect in ("read", "write"):
            legal |= pack_names.get(sect, set())
        ghost = sorted(k for k in row if k not in legal)
        if ghost:
            if sect in ("scout", "gate", "notify", "digest", "work", "consent",
                        "retention", "read_budget") or \
                    sect in REGISTRY_ONLY_SECTIONS or \
                    sect in _all_pack_sections():
                bad.append(f"[{sect}] unknown key(s) {ghost} "
                           f"(known: {sorted(legal)}) — a typo here is a "
                           f"setting that silently does nothing")
            else:
                bad.append(f"[{sect}] unknown key(s) {ghost} "
                           f"(known: {sorted(legal)})")
        for key, value in sorted(row.items()):
            if sect == "briefing" and key == "source":
                # An array of tables, not a list of names: `_briefing_source`
                # types every row while the file is read, and `config set`
                # refuses to write it. Checking it as a LIST here would call
                # every valid source a type error.
                continue
            if sect == "research" and key == "endpoint":
                # same rule: [[research.endpoint]] is typed by
                # `_research_endpoint`, and `config set` refuses it.
                continue
            why = _value_problem(sect, key, value)
            if why:
                bad.append(f"{key_path(sect, key)}: {why}")
    # ⑥: a pack section written on a deployment that is not on that pack. Every
    # key in it is legal — which is exactly why it needs its own sentence. The
    # alternative is the ⑤ lie in reverse: `explain` will happily answer for the
    # knob (the build does document it), so an operator who typed `[novel]` under
    # `[platform] id = facebook` gets no complaint at all and believes their
    # settings are installed. "Valid here, not here" is the truth, and it is the
    # difference between a silent platform and a silent config editor.
    active_pid = _safe_pack_id()
    for sect in sorted(_all_pack_sections()):
        row = cfg.raw.get(sect) or {}
        if not row or sect == active_pid:
            continue
        owner = _active_owner(sect)
        if not owner or owner == active_pid:
            # no loadable pack claims it: the top-level message above is the
            # honest one, because nothing in this build defines those keys
            continue
        bad.append(f"[{sect}] belongs to the {owner!r} platform pack, and this "
                   f"deployment is on {active_pid or 'no loadable platform'}: "
                   f"{len(row)} line(s) of valid settings that do nothing here — "
                   f"switch `[platform] id` to {owner!r} or delete the table, "
                   f"because a setting that reads as installed is how a quiet "
                   f"platform ends up blamed for the silence")
    for name, opts in (cfg.raw.get("providers") or {}).items():
        if not isinstance(opts, dict):
            continue
        known = provider_opt_keys(cfg, name)
        if not known:
            continue                      # third-party: its own options
        ghost = sorted(k for k in opts if k not in known and k != "secret_env")
        if ghost:
            warns.append(f"[providers.{name}] keys {ghost} are not read by "
                         f"the {name} provider (it reads "
                         f"{sorted(known)}) — unless a fork of it added them")
    return bad, warns
