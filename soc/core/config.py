"""The single config file (config/config.toml) + env-only secrets.

Design rules this module enforces:
  * ONE settings file. Secrets (tokens, channel ids) come from the
    environment only; .env is a convenience loader, never a place the tool
    writes to.
  * read/write providers are bound PER PURPOSE ([read]/[write] tables);
    a purpose bound to a provider that cannot do it is an error the doctor
    reports — the tool never silently degrades to another provider.
  * relative paths in the file resolve against the repo, never against the
    caller's cwd (that cwd bug cost a whole garbage profiles/ directory).
"""

import json
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .account_mode import DEFAULT_MODE as ACCOUNT_MODE_DEFAULT
from .paths import Paths, discover
from .shared.pacing.config import Limits

READ_ALIAS = {"daily_fetch_cap": "daily_cap", "median_gap_s": "median_gap_s",
              "gap_sigma": "gap_sigma", "floor_s": "floor_s",
              "active_hours": "active_hours"}
DEFAULT_READ = {"daily_cap": 120, "median_gap_s": 900.0, "gap_sigma": 0.7,
                "floor_s": 45.0, "active_hours": ""}

DEFAULT_SCOUT = {"patrol_median_s": 1800.0, "gap_sigma": 0.7, "floor_s": 300.0,
                 "active_hours": "08:00-23:00", "inter_fetch_s": "20-75",
                 "max_new_events_per_fetch": 25, "reply_limit": 25,
                 "ignore_authors": [], "replies": True, "max_age_days": 5}

# M0.2 ⑤: the voice the output speaks. Empty means "follow the active platform
# pack's own voice", which for Facebook is facebook's — so an unset value keeps every
# payload shape and every rc exactly as facebook v2 shipped them. Setting it asks for
# PTT's envelope or the neutral core voice without changing what any verb does:
# this knob changes the *shape* of an answer and the number a caller branches on,
# never what gets sent, which is why it is not a guarded knob (`consent` re-asks
# for changes that could put something on the wire; this cannot put anything
# anywhere). `dialect.TABLE` is the mapping itself.
DEFAULT_OUTPUT = {"dialect": ""}

DEFAULT_GATE = {"max_auto_len": 160, "hold_first_seen_author": True,
                "hold_notable_author": True, "hold_watch_author": True,
                "hold_sensitive_words": False,
                "hold_container_risk": "high", "max_draft_len": 200,
                # M0.2 ④: may a human force one send past a platform's own rule?
                # The rule comes from the pack; this says who gets the last word.
                "allow_block_override": True,
                "reply_window_h": 48.0, "words_path": "",
                "research_after_seen": 3}

DEFAULT_NOTIFY = {"provider": "json", "max_per_min": 6, "merge_after": 4}
DEFAULT_DIGEST = {"hour": 21, "enabled": True}
DEFAULT_WORK = {"max_send_attempts": 2, "stale_claim_h": 4.0,
                "refusal_attempts": 3}
# The consent ledger: until a human (or the agent acting for one) has granted
# consent, a deployment patrols, drafts and queues but does not really send.
# `require = false` is the opt-out, not the default: it means "I agree to
# whatever this config says, now and later".
DEFAULT_CONSENT = {"require": True, "recheck_guarded": True}
# How long scraped content is kept. The skeleton row of an event (who, what,
# when, where) stays forever so `facebook trace` still works; only the raw payload
# ages out. 0 everywhere = keep forever (a growing state/ is then your
# problem, and `facebook status` will tell you its size).
DEFAULT_RETENTION = {"events_days": 30, "drafts_days": 90, "audit_days": 60,
                     "max_db_mb": 200.0}

# Scheduled background briefings (soc/core/briefing.py). Off by default: this
# fetches operator-configured URLs, and a fresh deployment should not start
# making outbound requests because it happened to install the package. The
# shipped config/config.toml turns it on for this deployment with commented
# example sources; a test deployment gets exactly what it wrote.
DEFAULT_BRIEFING = {"enabled": False, "refresh_every_s": 1800.0,
                    "ttl_s": 21600.0, "max_items": 12, "max_chars": 2400,
                    "timeout_s": 10.0, "keep_s": 604800.0}

# Research (soc/core/research.py): the shared queue plus the search endpoints
# an operator is willing to be seen by. One free endpoint ships by default so a
# fresh deployment can answer "go find out" without a key; anything else is a
# declared [[research.endpoint]] row, never discovered at runtime.
DEFAULT_RESEARCH = {"enabled": True, "gap_s": 30.0, "timeout_s": 10.0,
                    "max_results": 5}
DEFAULT_RESEARCH_ENDPOINTS = [
    {"name": "ddg", "kind": "html",
     "url": "https://html.duckduckgo.com/html/?q={q}", "token_env": ""},
]

# Wind (soc/core/wind.py): the stock-topic heat watch. Off by default like
# briefing — a fresh deployment must not start reading its own history for
# stock talk nobody asked about. The symbols it watches are operator rows
# ([[wind.symbol]]), because the core refuses to guess which four digits or
# which company name a deployment means: 統一 without a declared alias list
# is a convenience store as often as it is a ticker.
DEFAULT_WIND = {"enabled": False, "refresh_every_s": 3600.0,
                "lookback_days": 7, "baseline_days": 28,
                "min_events": 3, "min_ratio": 2.0, "max_samples": 3,
                "symbol": []}

BRIEFING_SOURCE_KEYS = ("name", "kind", "url", "path", "weight", "enabled",
                        "items_path", "title_path", "url_path", "summary_path",
                        "published_path", "score_path", "format")

# Which atoms a `[[rule]] when` list may name was a constant here. It is not any
# more (M0.2 ④): the registry in soc/core/atoms.py is the table that knows, and it
# has to be the table, because a pack must be able to add its platform's own atoms
# (`ptt.big5_over_limit`) to the list a rule may name — a constant sitting in the
# config module could never have known what a pack would ship. Ask
# `soc.core.atoms.known_ids()`, or read them out of `facebook status --json` ->
# gate.atoms, or `facebook doctor` -> the `gate atoms` line.


def load_dotenv(path=None):
    """Tiny .env reader: KEY=VALUE lines, # comments, quotes stripped.
    Never overwrites a variable already set in the real environment."""
    p = Path(path) if path else discover().repo / ".env"
    if not p.exists():
        return 0
    n = 0
    for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
        ln = ln.split("#", 1)[0].strip()
        if not ln or "=" not in ln or ln.startswith("export "):
            ln = ln[7:].strip() if ln.startswith("export ") else ln
        if not ln or "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        k, v = k.strip(), v.strip().strip("'\"")
        if k and k not in os.environ:
            os.environ[k] = v
            n += 1
    return n


def _toml_bool(value):
    """A TOML bool, or a text spelling of one.

    `[write] no_send = false` used to arrive as the *string* "False", and
    bool("False") is True — so the documented first-week dry-run switch could
    be turned on but never off. Values get typed here, once, at the boundary.
    """
    if isinstance(value, bool):
        return value
    low = str(value).strip().lower()
    if low in ("true", "1", "yes", "on"):
        return True
    if low in ("false", "0", "no", "off", ""):
        return False
    raise ValueError(f"expected true or false, got {value!r}")


def _merge(default, given):
    out = dict(default)
    for k, v in (given or {}).items():
        if k not in out:
            raise ValueError(f"unknown config key: {k!r} "
                             f"(allowed: {sorted(out)})")
        out[k] = v
    return out


def _read_toml(path):
    """One layer of config, or {} if it does not exist.

    A malformed local.toml is not papered over: `facebook config set` wrote it, so
    the honest message says the machine-owned file is broken and that deleting
    it is safe (which it is, since config.toml still carries every setting).
    """
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        if str(path).endswith("local.toml"):
            raise ValueError(f"{path}: {e} — this file is machine-written by "
                             f"`@PROG@ config set`; deleting it is safe (its "
                             f"settings fall back to config/config.toml)")
        raise


def _deep_merge(base, over):
    """Layer `over` on `base`: tables merge key by key, everything else
    replaces. So a local.toml that declares [[rule]] replaces the rules from
    config.toml rather than adding to them — saying so is cheaper than
    someone discovering it while the tool refuses to fire a rule they could
    have sworn they configured."""
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _section_number(section, name, value, *, integer=False, minimum=0.0):
    """One typed number from a config section, refused before it can look OK."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"[{section}] {name} wants a number, got {value!r}")
    if integer:
        if float(value) != int(value):
            raise ConfigError(f"[{section}] {name} wants a whole number, "
                              f"got {value!r}")
        value = int(value)
    else:
        value = float(value)
    if value < minimum:
        raise ConfigError(f"[{section}] {name} must be {minimum:g} or more, "
                          f"got {value!r}")
    return value


def _briefing_number(name, value, *, integer=False, minimum=0.0):
    return _section_number("briefing", name, value, integer=integer,
                           minimum=minimum)


def _briefing_source(raw, index):
    """One `[[briefing.source]]` row, typed and refused before it can look OK.

    The failure worth preventing is a source that loads, looks configured in
    `config show`, and silently contributes nothing: a typo in `kind`, a URL
    missing its scheme, a duplicate name whose rows overwrite each other.
    """
    if not isinstance(raw, dict):
        raise ConfigError(f"[[briefing.source]] #{index + 1} must be a table")
    unknown = sorted(set(raw) - set(BRIEFING_SOURCE_KEYS))
    if unknown:
        raise ConfigError(
            f"[[briefing.source]] #{index + 1} has unknown key(s) {unknown} "
            f"(known: {', '.join(BRIEFING_SOURCE_KEYS)})")
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ConfigError(f"[[briefing.source]] #{index + 1} needs a name")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
        raise ConfigError(
            f"[[briefing.source]] name {name!r}: use letters, digits, dot, "
            f"dash or underscore (it is the id printed in prompts and status)")
    kind = str(raw.get("kind") or "rss").strip().lower()
    if kind not in ("rss", "json", "file"):
        raise ConfigError(
            f"[[briefing.source]] {name}: kind {kind!r} is not one of "
            f"rss, json, file")
    url = str(raw.get("url") or "").strip()
    path = str(raw.get("path") or "").strip()
    if kind in ("rss", "json"):
        if not url:
            raise ConfigError(f"[[briefing.source]] {name}: {kind} needs `url`")
        if urlsplit(url).scheme not in ("http", "https"):
            raise ConfigError(
                f"[[briefing.source]] {name}: url {url!r} is not http(s); "
                f"local notes use kind = \"file\" and `path`")
    elif not path:
        raise ConfigError(f"[[briefing.source]] {name}: file needs `path`")
    weight = _briefing_number("weight", raw.get("weight", 1.0))
    fmt = str(raw.get("format") or "").strip().lower()
    if fmt and fmt not in ("jsonl", "text"):
        raise ConfigError(
            f"[[briefing.source]] {name}: format {fmt!r} is not jsonl or text")
    return {
        "name": name, "kind": kind, "url": url, "path": path,
        "weight": weight, "enabled": _toml_bool(raw.get("enabled", True)),
        "items_path": str(raw.get("items_path") or "items"),
        "title_path": str(raw.get("title_path") or "title"),
        "url_path": str(raw.get("url_path") or "url"),
        "summary_path": str(raw.get("summary_path") or "summary"),
        "published_path": str(raw.get("published_path") or "published"),
        "score_path": str(raw.get("score_path") or "score"),
        "format": fmt,
    }


def _briefing_settings(raw):
    """`[briefing]` -> typed dials, refusing a typo or a string-of-a-number.

    `_merge` is enough for sections whose values are read forgivingly; this
    one schedules outbound requests, so a `"1800"` that reached the pacer as
    text would turn "every 30 minutes" into "every round" without saying so.
    """
    if raw is not None and not isinstance(raw, dict):
        raise ConfigError("[briefing] must be a table, not a scalar")
    raw = dict(raw or {})
    known = set(DEFAULT_BRIEFING) | {"source"}
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ConfigError(f"[briefing]: unknown key(s) {unknown} "
                          f"(known: {sorted(known)})")
    out = dict(DEFAULT_BRIEFING)
    out["enabled"] = _toml_bool(raw.get("enabled", out["enabled"]))
    # (key, integer, minimum): a timeout of 0 is not "no timeout", it is a
    # socket that fails before the server answers, so it is refused here
    # instead of being reported as a broken source every round.
    for key, integer, minimum in (
            ("refresh_every_s", False, 0.0), ("ttl_s", False, 0.0),
            ("max_items", True, 0.0), ("max_chars", True, 0.0),
            ("timeout_s", False, 1.0), ("keep_s", False, 0.0)):
        out[key] = _briefing_number(key, raw.get(key, out[key]),
                                    integer=integer, minimum=minimum)
    return out


def _briefing_sources(raw):
    """`[[briefing.source]]` rows, each checked, names unique."""
    rows = (raw or {}).get("source") or []
    if isinstance(rows, dict):              # a lone table is one source
        rows = [rows]
    out, seen = [], set()
    for i, row in enumerate(rows):
        src = _briefing_source(row, i)
        if src["name"] in seen:
            raise ConfigError(
                f"[[briefing.source]] name {src['name']!r} is used twice; the "
                f"name is the row's id in the state db, so the second would "
                f"overwrite the first")
        seen.add(src["name"])
        out.append(src)
    return out


def _wind_symbols(raw):
    """`[[wind.symbol]]` rows: one watched ticker + its aliases.

    Deliberately NOT fuzzy: the loader checks the shape (a row is a table,
    the symbol is non-empty, the symbol is unique — it is the row's id in
    wind_observations, a duplicate would silently overwrite), and the
    matching itself is wind.py's deterministic string work. Deciding whether
    「統一」 in a given post means the ticker is the wind order's question.
    """
    rows = (raw or {}).get("symbol") or []
    if isinstance(rows, dict):              # a lone table is one row
        rows = [rows]
    out, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise ConfigError("[[wind.symbol]] rows must be tables "
                              "(symbol = \"...\", aliases = [...])")
        sym = str(row.get("symbol") or "").strip()
        if not sym:
            raise ConfigError("[[wind.symbol]] needs a symbol — the row "
                              "watches something; say what")
        if sym in seen:
            raise ConfigError(
                f"[[wind.symbol]] symbol {sym!r} is declared twice; the "
                f"symbol is the row's id in wind_observations, so the "
                f"second would overwrite the first")
        seen.add(sym)
        aliases = row.get("aliases") or []
        if isinstance(aliases, str):
            aliases = [a for a in aliases.split(",") if a.strip()]
        aliases = [str(a).strip() for a in aliases if str(a).strip()]
        out.append({"symbol": sym, "aliases": aliases})
    return out


def _wind_settings(raw):
    """`[wind]` -> typed dials, refusing a typo or a string-of-a-number
    (same rule as `[briefing]`/`[research]`: an untyped "2" that reached the
    heat math as text would turn "double the baseline" into "always")."""
    if raw is not None and not isinstance(raw, dict):
        raise ConfigError("[wind] must be a table, not a scalar")
    raw = dict(raw or {})
    known = set(DEFAULT_WIND)
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ConfigError(f"[wind]: unknown key(s) {unknown} "
                          f"(known: {sorted(known)})")
    out = dict(DEFAULT_WIND)
    out["enabled"] = _toml_bool(raw.get("enabled", out["enabled"]))
    for key, integer, minimum in (
            ("refresh_every_s", False, 0.0), ("lookback_days", True, 1),
            ("baseline_days", True, 2), ("min_events", True, 1),
            ("min_ratio", False, 1.0), ("max_samples", True, 1)):
        out[key] = _briefing_number(key, raw.get(key, out[key]),
                                    integer=integer, minimum=minimum)
    out["symbol"] = _wind_symbols(raw)
    return out


def _research_settings(raw):
    """`[research]` -> typed dials.

    Same reason as `[briefing]`: a `"30"` that reached the shared queue as
    text would turn the machine-wide gap into "no gap" without saying so.
    """
    if raw is not None and not isinstance(raw, dict):
        raise ConfigError("[research] must be a table, not a scalar")
    raw = dict(raw or {})
    known = set(DEFAULT_RESEARCH) | {"endpoint", "endpoints"}
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ConfigError(f"[research]: unknown key(s) {unknown} "
                          f"(known: {sorted(known)})")
    out = dict(DEFAULT_RESEARCH)
    out["enabled"] = _toml_bool(raw.get("enabled", out["enabled"]))
    for key, integer, minimum in (("gap_s", False, 0.0),
                                  ("timeout_s", False, 1.0),
                                  ("max_results", True, 1.0)):
        out[key] = _section_number("research", key, raw.get(key, out[key]),
                                   integer=integer, minimum=minimum)
    return out


ENDPOINT_KINDS = ("html", "json")


def _research_endpoint(raw, index):
    """One `[[research.endpoint]]` row: a URL template and how to read it."""
    if not isinstance(raw, dict):
        raise ConfigError(f"[[research.endpoint]] #{index + 1} must be a table")
    known = {"name", "kind", "url", "token_env", "items_path", "title_path",
             "url_path", "summary_path"}
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ConfigError(f"[[research.endpoint]] #{index + 1} has unknown "
                          f"key(s) {unknown} (known: {sorted(known)})")
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ConfigError(f"[[research.endpoint]] #{index + 1} needs a name")
    kind = str(raw.get("kind") or "html").strip().lower()
    if kind not in ENDPOINT_KINDS:
        raise ConfigError(f"[[research.endpoint]] {name}: kind {kind!r} is not "
                          f"one of {list(ENDPOINT_KINDS)}")
    url = str(raw.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ConfigError(f"[[research.endpoint]] {name}: url {url!r} is not "
                          f"http(s)")
    if "{q}" not in url:
        raise ConfigError(
            f"[[research.endpoint]] {name}: url needs a {{q}} placeholder, "
            f"else the query is never sent anywhere")
    out = {"name": name, "kind": kind, "url": url,
           "token_env": str(raw.get("token_env") or "")}
    if kind == "json":
        out.update(
            items_path=str(raw.get("items_path") or "items"),
            title_path=str(raw.get("title_path") or "title"),
            url_path=str(raw.get("url_path") or "url"),
            summary_path=str(raw.get("summary_path") or "summary"))
    return out


def _research_endpoints(raw, settings):
    """The `[[research.endpoint]]` rows, in the order `endpoints` picks.

    With nothing declared the shipped free endpoint is used; with rows declared
    and no `endpoints` key, declaration order is the order they are tried.
    """
    raw = dict(raw or {})
    rows = raw.get("endpoint") or []
    if isinstance(rows, dict):              # a lone table is one endpoint
        rows = [rows]
    declared = ([_research_endpoint(r, i) for i, r in enumerate(rows)]
                if rows else [dict(e) for e in DEFAULT_RESEARCH_ENDPOINTS])
    by_name = {e["name"]: e for e in declared}
    if len(by_name) != len(declared):
        raise ConfigError("[[research.endpoint]] names must be unique")
    wanted = raw.get("endpoints")
    if wanted is None:
        return declared
    if not isinstance(wanted, list) or \
            any(not isinstance(n, str) for n in wanted):
        raise ConfigError("[research] endpoints must be a list of names")
    unknown = [n for n in wanted if n not in by_name]
    if unknown:
        raise ConfigError(f"[research] endpoints names {unknown} but only "
                          f"{sorted(by_name)} are declared")
    return [by_name[n] for n in wanted]


@dataclass
class Rule:
    """A `[[rule]]` row: conditions, and what to do when they all match."""
    when: list
    then: dict
    name: str = ""

    def __post_init__(self):
        if not self.name:
            self.name = "+".join(self.when)
        gate = self.then.get("gate")
        if isinstance(gate, str):
            key = gate.strip().lower()
            self.then["gate"] = GATE_SYNONYMS.get(key, key)


# The rule vocabulary, normalised once, at load. `approval` is the word a person
# reaches for first — it is what `facebook pending` calls the state a held draft is in
# — and the shipped config.toml has always used it, while the gate recognised only
# the string "hold" and treated everything else as tier. So
# `then = { gate = "approval" }` meant auto-send (M0.2 ④ found this while writing a
# test about what a rule may and may not overrule). Of the two directions a mistake
# like this can go, that is the expensive one: an operator who asked for approval
# got an answer sent anyway, overruled by a string.
#
# The synonyms exist so that a reasonable word cannot be wrong. What they do not do
# is let an unreadable value fall through to tier in silence: `Config.problems()`
# now refuses a `then.gate` that is neither tier nor hold, and names the canonical
# spelling.
GATE_SYNONYMS = {"approval": "hold", "pending": "hold", "await_human": "hold",
                 "wait": "hold", "auto": "tier", "queue": "tier", "send": "tier"}
GATE_ACTIONS = ("tier", "hold")


@dataclass
class Config:
    paths: Paths
    raw: dict = field(default_factory=dict)
    # the two layers `raw` was merged from, kept so `config show` can name
    # where an effective value came from instead of guessing
    raw_base: dict = field(default_factory=dict)
    raw_local: dict = field(default_factory=dict)
    identity: str = "personal-1"
    no_send: bool = False           # the tool-wide dry run ([write] no_send)
    tz: str = "Asia/Taipei"
    locale: str = "zh-TW"
    # Which platform pack this deployment talks to (M0.2 ③). The literal here
    # must keep agreeing with `packs.DEFAULT_ID` — a test asserts it, because the
    # two defaults drifting apart would mean `status` and a bare install
    # disagreeing about which site they are on.
    platform: str = "facebook"
    # ...and who said so: "config" (this file or local.toml), "default" (the
    # built-in), or "$SOC_PLATFORM". `status` and `doctor` print it, because a
    # built-in default that looks like an operator's decision is how a
    # deployment ends up on a platform nobody chose.
    platform_source: str = "default"
    # Facebook account mode (A|C) and its resolved plan. The mode is read
    # from `[platform] account_mode`; the plan turns it into profile paths.
    # A = the scraper owns a separate read profile; C = the core owns one
    # browser and the reader shares it. See soc/core/account_mode.py.
    account_mode: str = ACCOUNT_MODE_DEFAULT
    account_plan: dict = field(default_factory=dict)
    # M0.2 ⑤: which output voice to speak ("" = follow the platform pack). The
    # provenance is deliberately not stored on Config: `dialect.bind()` records
    # who chose it (the flag, the environment, this file, or the pack) and
    # `status` prints that answer, which is the difference between "the JSON
    # changed shape" and being able to say why it changed shape.
    output: dict = field(default_factory=DEFAULT_OUTPUT.copy)
    identities: dict = field(default_factory=dict)      # id -> cfg dict
    read: dict = field(default_factory=dict)            # purpose -> provider
    write: dict = field(default_factory=dict)           # kind/purpose -> provider
    providers: dict = field(default_factory=dict)       # name -> opts dict
    limits: Limits = None
    read_limits: dict = field(default_factory=DEFAULT_READ.copy)
    scout: dict = field(default_factory=DEFAULT_SCOUT.copy)
    gate: dict = field(default_factory=DEFAULT_GATE.copy)
    notify: dict = field(default_factory=DEFAULT_NOTIFY.copy)
    digest: dict = field(default_factory=DEFAULT_DIGEST.copy)
    work: dict = field(default_factory=DEFAULT_WORK.copy)
    consent: dict = field(default_factory=DEFAULT_CONSENT.copy)
    retention: dict = field(default_factory=DEFAULT_RETENTION.copy)
    # Scheduled background briefings (soc/core/briefing.py): the dials, plus
    # the operator's `[[briefing.source]]` rows already typed and checked. Both
    # are plain data so `briefing show` can print exactly what will be fetched
    # without re-reading the file.
    briefing: dict = field(default_factory=DEFAULT_BRIEFING.copy)
    briefing_sources: list = field(default_factory=list)
    # Research (soc/core/research.py): the shared queue's dials, and the
    # operator-declared search endpoints in the order they are tried.
    research: dict = field(default_factory=DEFAULT_RESEARCH.copy)
    research_endpoints: list = field(default_factory=list)
    # Wind (soc/core/wind.py): the heat-watch dials, with the parsed
    # [[wind.symbol]] rows living under ["symbol"] so one dict carries the
    # whole feature (and `config explain wind.symbol` shows what was parsed).
    wind: dict = field(default_factory=DEFAULT_WIND.copy)
    rules: list = field(default_factory=list)

    # ------------------------------------------------------------- bindings
    def read_provider(self, purpose):
        return self.read.get(purpose, "")

    def write_provider(self, kind):
        from .providers.base import WRITE_PURPOSE
        purpose = WRITE_PURPOSE.get(kind, kind)
        return (self.write.get(kind) or self.write.get(purpose)
                or self.write.get("default") or self.read_provider(purpose))

    def provider_opts(self, name):
        return dict(self.providers.get(name) or {})

    # ------------------------------------------------- the machine-written layer
    def update_local(self, section, key, value):
        """`facebook config set` writes here: config.toml stays the commented,
        human-owned file (see update_local's docstring)."""
        return update_local(self, section, key, value)

    def unset_local(self, section, key):
        return unset_local(self, section, key)

    def reload(self):
        """Re-read the layers (used by `facebook onboard`, which writes several
        keys and then has to report and hash the result, not the stale
        snapshot it started with)."""
        return load(self.paths.config, state=self.paths.state,
                    data=self.paths.data)

    def secrets(self, name):
        """Env-var-backed secrets for a provider: declares which env names it
        needs, returns {env_name: value_or_''} so the doctor can report the
        missing ones instead of the provider crashing."""
        out = {}
        for key, env in (self.provider_opts(name).get("secret_env") or
                         {}).items():
            out[key] = os.environ.get(str(env), "")
        return out

    def missing_secrets(self, name):
        return sorted(k for k, v in self.secrets(name).items() if not v)

    def identity_cfg(self, identity=None):
        """An identity = one logged-in account/profile (or one Page token).

        `kind` picks the shape: "browser" (persistent Chromium profile) or
        "api" (token). Falls back to a synthetic browser identity built from
        the top-level keys, so a minimal config still runs."""
        ident = identity or self.identity
        cfg = dict(self.identities.get(ident) or {})
        if not cfg:
            prov = self.read_provider("feed")
            cfg = {"id": ident,
                   "kind": "api" if prov == "api" else "browser"}
        cfg.setdefault("id", ident)
        cfg.setdefault("tz", self.tz)
        cfg.setdefault("locale", self.locale)
        cfg.setdefault("timezone", cfg.get("tz", self.tz))
        cfg.setdefault("headless", True)
        cfg.setdefault("channel", "")
        if cfg["kind"] == "browser":
            given = cfg.get("profile_dir")
            if not given:
                # the default lives under the STATE dir, because --state /
                # SOC_HOME (or the legacy FACEBOOK_HOME) relocates runtime data; resolve() is repo-relative
                # and would keep a moved deployment pointing back at the repo
                # (a login in one folder, a browser profile in another)
                cfg["user_data_dir"] = str(self.paths.profile(ident))
            else:
                p = Path(str(given))
                if not p.is_absolute() and p.parts and p.parts[0] == "state":
                    p = Path(*p.parts[1:])   # --state already picked that root
                cfg["user_data_dir"] = str(p if p.is_absolute()
                                           else self.paths.state / p)
        return cfg

    def resolve(self, p):
        """Repo-relative path resolution (cwd-independent)."""
        p = Path(str(p))
        return p if p.is_absolute() else (self.paths.repo / p).resolve()

    def read_words(self):
        path = Path(str(self.gate.get("words_path") or
                        self.paths.words))
        if not path.is_absolute():
            path = self.resolve(path)
        try:
            return [w.strip().lower() for w in
                    path.read_text(encoding="utf-8",
                                   errors="replace").splitlines()
                    if w.strip() and not w.startswith("#")]
        except FileNotFoundError:
            return []

    # ------------------------------------------------------------- problems
    def problems(self):
        """Config-level errors only (provider capability checks live in
        soc.core.doctor, which can import the providers).

        Key names and value types are the registry's job (soc.core.knobs): one
        table answers "is this spelled right", "is this the right type" and
        "does changing this need your consent", and three commands read the
        same answer instead of each keeping their own idea of the file.

        Memoized per instance, because `facebook status` and `facebook risk` ask this on
        every round and the walk (every documented key, plus a near-miss
        similarity search for anything unrecognised) is pure: a Config is a
        snapshot of the two layers as they were at load, `update_local` writes
        the file without touching this object, and the caller decides whether to
        `reload()` — which builds a new one. So the answer cannot go stale
        underneath the object that cached it.
        """
        memo = getattr(self, "_problems_memo", None)
        if memo is not None:
            self._knob_warnings = memo[1]
            self._atom_warnings = memo[2] if len(memo) > 2 else []
            return list(memo[0])
        from . import knobs
        bad, warns = knobs.problems(self)
        self._knob_warnings = warns
        for name, opts in self.providers.items():
            if not isinstance(opts, dict):
                bad.append(f"[providers.{name}] must be a table")
        if self.limits is None:
            bad.append("[limits] missing")
        if self.identity not in self.identities or not self.identities[
                self.identity]:
            bad.append(f"identity {self.identity!r} has no [[account]] row in "
                       f"config.toml (known: {sorted(self.identities)})")
        unused = sorted(set(self.identities) - {self.identity})
        if unused:
            bad.append(f"[[account]] rows nobody uses: {unused} — delete them "
                       f"or point `identity` at one")
        if not (0 <= self.digest["hour"] <= 23):
            bad.append("[digest] hour must be 0-23")
        if self.gate["max_auto_len"] <= 0:
            bad.append("[gate] max_auto_len must be > 0")
        # Which atoms a `[[rule]] when` may name is the registry's answer now, not
        # a constant in this file (M0.2 ④). The set used to live here as well as in
        # the gate — a fourth copy of a fact that already had one home, which is this
        # repo's most reliable way to invent a bug — and the moment a pack could
        # contribute `ptt.big5_over_limit`, this constant would have started calling a
        # rule that works a typo. So the check goes through the same table that
        # answers, and a rule naming something nothing can evaluate is reported as a
        # config problem instead of simply never firing: "the rule does not match" and
        # "the rule could never have matched" look identical from `pending`, and only
        # one of them is a policy decision somebody made on purpose.
        from . import atoms
        atom_bad, atom_warns = atoms.problems(self)
        bad += atom_bad
        self._atom_warnings = atom_warns
        for r in self.rules:
            if "gate" in r.then:
                g = str(r.then["gate"] or "").strip().lower()
                if g == "block":
                    bad.append(
                        "[[rule]] " + r.name + ': then.gate = "block" is not '
                        "something a rule can do. `block` is the platform "
                        "refusing this text as written — a claim about the site, "
                        "not an operator's preference — and only the pack can "
                        "make that claim (text_limits() / gate_atoms(), see "
                        "soc/core/atoms.py). What you probably mean: "
                        'gate = "hold" (a human decides). The other reading is '
                        "worse: a rule that says block is a rule that does "
                        "nothing, which is how a policy gets believed and never "
                        "applied")
                elif g not in GATE_ACTIONS:
                    bad.append(
                        "[[rule]] " + r.name + ": then.gate = " + repr(g) +
                        " is not one of " + " / ".join(GATE_ACTIONS) +
                        " (the synonyms this file normalises on load: "
                        "approval|pending|wait -> hold, auto|queue|send -> tier). "
                        "Before this was checked an unrecognised value fell "
                        "through to tier, so an operator who wrote \"approval\" "
                        "got an auto-send — the wrong direction to be wrong in, "
                        "and silent either way")
            ghost_then = [k for k in r.then
                          if k not in ("gate", "notify", "verdict")]
            if ghost_then:
                bad.append(f"[[rule]] {r.name}: unknown then "
                           f"{ghost_then} (gate|notify|verdict)")
        self._problems_memo = (list(bad), warns, atom_warns)
        return list(bad)

    def warnings(self):
        """Soft config findings: a provider option key the provider does not
        read is worth saying out loud, but a third-party provider may have
        added options of its own, so it is not a failure. The same is true of a
        platform text limit written in a codec this Python cannot encode with:
        the limit still gets enforced, the long way round — a human holding the
        draft, because the atom that would have measured it answered "I cannot
        tell" rather than guessing (M0.2 ④).
        """
        self.problems()          # fills _knob_warnings and _atom_warnings
        return (list(getattr(self, "_knob_warnings", [])) +
                list(getattr(self, "_atom_warnings", [])))


class ConfigError(ValueError):
    """A written config value the loader cannot use, said once and plainly.

    This used to be `raise SystemExit(f"[limits]: {e}")` from inside the loader.
    That got the one thing right (a bad value stops the run with one line rather
    than a traceback) and three things wrong, all of them ⑤'s subject: the exit
    number was whatever SystemExit defaults to instead of coming from the dialect
    table, the reason it stopped existed only inside a sentence, and a caller that
    had asked for a JSON envelope got an empty stdout instead of one — because the
    loader, which is a library, had already decided the shape of a CLI's failure.
    Raising means `main` decides: the message stays verbatim (an operator who saw
    this line before sees the same line now), the reason is `config_type`, the
    number comes from the table, and the voice in force gets its own envelope.
    """


def load(config=None, state=None, data=None, env=True):
    paths = discover(config, state, data)
    paths.ensure()
    if env:
        load_dotenv(paths.repo / ".env")
    base_raw = _read_toml(paths.config)
    local_raw = _read_toml(paths.local_config)
    raw = _deep_merge(base_raw, local_raw)
    c = Config(paths=paths, raw=raw, raw_base=base_raw, raw_local=local_raw)
    c.identity = str(raw.get("identity") or "personal-1")
    c.tz = str(raw.get("tz") or "Asia/Taipei")
    c.locale = str(raw.get("locale") or "zh-TW")
    # The platform, in two spellings, because a person reaching for this dial
    # will write the short one first: `[platform] id = "facebook"` (a table, the
    # form the registry and `config set` use) and a bare top-level
    # `platform = "facebook"` (a scalar, friendlier to hand-edit). Whichever
    # they wrote, an unset value means the built-in default and `status` reports
    # that as source="default", so "which site am I on, and who said so" always
    # has one answer.
    _plat = raw.get("platform")
    _said = str((_plat.get("id") if isinstance(_plat, dict) else _plat)
                or "").strip().lower()
    c.platform = _said or "facebook"
    c.platform_source = "config" if _said else "default"
    # The output voice, with the same two spellings and the same rule about
    # silence: an unset value is not "facebook by decision", it is "ask the pack", and
    # `dialect.bind()` reports which of the five layers actually spoke. Reading
    # `[output] dialect` here rather than at print time matters: a typo in a voice
    # name has to become a config problem (`status`, `doctor`, `config set`
    # refusing), not a crash in the middle of writing an answer.
    _out = raw.get("output")
    _voice = str((_out.get("dialect") if isinstance(_out, dict) else _out)
                 or raw.get("dialect") or "").strip().lower()
    c.output["dialect"] = _voice
    # one row per logged-in account: [[account]] id = "...", kind =
    # "browser"|"api". The top-level `identity` selects which one this
    # deployment writes as. (They cannot share a name: TOML forbids a scalar
    # and an array of tables with the same key, which is exactly the mistake
    # `identity = "x"` + `[[identity]]` would be.)
    c.identities = {str(a.get("id") or f"acct{i}"): dict(a)
                    for i, a in enumerate(raw.get("account", []))
                    if isinstance(a, dict)}
    c.identities.setdefault(c.identity, {"id": c.identity, "kind": "browser"})
    # -- Facebook account mode: A (split read profile) or C (one browser).
    # One key, one source: the scraper reads the same [platform] table, and
    # its params.yaml deliberately has no account-mode key. `resolve_for`
    # reads the per-account overrides, so this file keeps no second copy of
    # the path rules.
    from .account_mode import ModeError, resolve_for as _account_plan
    try:
        _plan = _account_plan(
            c, (_plat.get("account_mode") if isinstance(_plat, dict) else None))
    except ModeError as e:
        raise ConfigError(f"[platform] account_mode: {e}") from e
    c.account_mode = _plan.mode
    c.account_plan = _plan.as_dict()
    # The names a platform may bind are now its pack's answer, not a constant
    # in this file (see soc/core/packs.py::bind_names for why the law moved).
    from . import packs as _packs        # late: the registry reads entry points,
    core_names = {                       # and a pack can only be resolved while
        "read": ("feed", "comments", "replies", "profile", "default"),
        "write": ("comment", "reply", "post", "react", "page_comment",
                  "group_comment", "reply_comment", "group_post", "page_post",
                  "no_send", "default"),
    }
    extra = _packs.bind_names(str((raw.get("platform") or {})
                                  .get("id") or ""))
    for sect in ("read", "write"):
        known = set(core_names[sect]) | extra.get(sect, set())
        table = dict(raw.get(sect) or {})
        for k in table:
            if k not in known:
                raise ValueError(f"[{sect}] unknown purpose {k!r} "
                                 f"(known: {sorted(known)})")
        getattr(c, sect).update({k: str(v) for k, v in table.items()})
    if not c.read:
        c.read = {"feed": "browser", "comments": "browser",
                  "replies": "browser", "profile": "browser"}
    if not c.write:
        c.write = {"comment": c.read["feed"], "reply": c.read["feed"],
                   "post": c.read["feed"], "react": c.read["feed"]}
    # `[write] no_send` is a switch parked inside the bindings table. Pull it
    # into a typed field and out of the bindings: leaving the string "False"
    # there made bool() read it as True, and the doctor iterates that table
    # when it reports which provider serves which purpose.
    c.no_send = _toml_bool((raw.get("write") or {}).get("no_send", False))
    c.write.pop("no_send", None)
    c.providers = {k: dict(v) for k, v in (raw.get("providers") or {}).items()
                   if isinstance(v, dict)}
    try:
        c.limits = Limits.from_mapping(dict(raw.get("limits") or {}))
    except (TypeError, ValueError) as e:
        raise ConfigError(f"[limits]: {e}")
    rl = dict(DEFAULT_READ)
    given = dict(raw.get("read_budget") or {})
    for k, v in given.items():
        if k not in READ_ALIAS:
            raise ConfigError(f"[read_budget]: unknown key {k!r} "
                              f"(known: {sorted(READ_ALIAS)})")
        rl[READ_ALIAS[k]] = v
    c.read_limits = rl
    c.scout = _merge(DEFAULT_SCOUT, raw.get("scout"))
    c.gate = _merge(DEFAULT_GATE, raw.get("gate"))
    c.notify = _merge(DEFAULT_NOTIFY, raw.get("notify"))
    c.digest = _merge(DEFAULT_DIGEST, raw.get("digest"))
    c.work = _merge(DEFAULT_WORK, raw.get("work"))
    c.consent = _merge(DEFAULT_CONSENT, raw.get("consent"))
    c.retention = _merge(DEFAULT_RETENTION, raw.get("retention"))
    c.briefing = _briefing_settings(raw.get("briefing"))
    c.briefing_sources = _briefing_sources(raw.get("briefing"))
    c.research = _research_settings(raw.get("research"))
    c.research_endpoints = _research_endpoints(raw.get("research"), c.research)
    c.wind = _wind_settings(raw.get("wind"))
    for r in raw.get("rule", []):
        when = r.get("when") or []
        if isinstance(when, str):
            when = [when]
        c.rules.append(Rule(when=[str(w) for w in when],
                            then=dict(r.get("then") or {}),
                            name=str(r.get("name") or "")))
    # Bind the pack to the config that was actually loaded (M0.2 ③): two
    # deployments in one process — the test harness does exactly this, and so
    # does `soc find/trace` forwarding to another platform — must not leak each
    # other's container grammar, and a pack that cannot load should be reported
    # where a person looks (`status`, `doctor`), not inside a send. A local
    # import keeps config -> packs -> (nothing) with no cycle.
    from . import packs as _packs
    _packs.bind(c)
    return c


# ------------------------------------------------------- the local layer
#
# config.toml is the file a person owns: it is commented, and those comments
# are the documentation. tomllib is read-only, so a verb that wanted to edit
# it would have to write TOML by hand and would flatten the explanations that
# make it worth reading. So machine writes go to local.toml beside it, and
# `facebook config show` says which layer each effective value came from.


def local_header():
    """The comment at the top of machine-written local.toml.

    This text goes into a *file*, not through `dialect.expand`, so it has to
    ask for the program name where it is written rather than at import time.
    The late import keeps config -> packs free of a cycle.
    """
    from . import dialect
    lines = (
        "# written by @PROG@ verbs (`@PROG@ config set`, `@PROG@ onboard`,\n"
        "# `@PROG@ consent`). Safe to hand-edit; the tool rewrites the keys\n"
        "# it manages, so keep long explanations in config/config.toml or\n"
        "# get them on the command line with `@PROG@ config explain <key>`.\n"
        "# Layer order: local.toml > config.toml > built-in defaults.\n"
        "# Tables merge key by key; a table or [[array]] written here\n"
        "# REPLACES that table/array from config.toml instead of appending.\n"
        "# Deleting this whole file is safe: every setting falls back to\n"
        "# config.toml.\n"
    )
    return dialect.expand(lines)


def _toml_value(v):
    if isinstance(v, bool):                 # before int: bool IS an int
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    raise ValueError(f"cannot write a {type(v).__name__} into local.toml")


def dump_toml(obj):
    """TOML for the small, machine-owned shape local.toml uses: scalars,
    tables, and tables of tables. Parent tables sort before their children
    (`[providers.api]` before `[providers.api.secret_env]`)."""
    scalars = {k: v for k, v in obj.items() if not isinstance(v, dict)}
    tables = {k: v for k, v in obj.items() if isinstance(v, dict)}
    lines = [f"{k} = {_toml_value(v)}" for k, v in scalars.items()]
    for name in sorted(tables):
        row = tables[name]
        flat = {k: v for k, v in row.items() if not isinstance(v, dict)}
        nested = {k: v for k, v in row.items() if isinstance(v, dict)}
        lines.append("")
        lines.append(f"[{name}]")
        lines += [f"{k} = {_toml_value(v)}" for k, v in flat.items()]
        for sub in sorted(nested):
            lines.append("")
            lines.append(f"[{name}.{sub}]")
            lines += [f"{k} = {_toml_value(v)}"
                      for k, v in nested[sub].items()]
    return "\n".join(lines).rstrip() + "\n"


def _where(section, key):
    """Where a key lives inside a layer, as (container, leaf)."""
    if section == "top":
        return None, key
    if section == "providers":
        name, _, opt = str(key).partition(".")
        return ("providers", name), opt
    return (section,), key


def _locate(local, section, key, create=False):
    """Walk (and optionally create) the table a key belongs to."""
    path, leaf = _where(section, key)
    if path is None:
        return local, leaf
    node = local
    for part in path:
        if part not in node or not isinstance(node[part], dict):
            if not create:
                return None, leaf
            node[part] = {}
        node = node[part]
    return node, leaf


def update_local(cfg, section, key, value):
    """Write one key into the local layer and say what it now is."""
    local = dict(_read_toml(cfg.paths.local_config))
    node, leaf = _locate(local, section, key, create=True)
    node[leaf] = value
    path = cfg.paths.local_config
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(local_header() + dump_toml(local), encoding="utf-8",
                    newline="\n")
    return {"path": str(path), "section": section, "key": key,
            "written": value, "layer": "local.toml"}


def unset_local(cfg, section, key):
    """Drop a key from the local layer so the value falls back to
    config.toml (or the built-in default). Returns None if this layer never
    set it — the verb says so instead of pretending it undid something."""
    local = dict(_read_toml(cfg.paths.local_config))
    node, leaf = _locate(local, section, key)
    if node is None or leaf not in node:
        return None
    before = node.pop(leaf)
    # an empty table is noise in a machine-written file, so drop it
    for name in sorted(({section} if section != "top" else set())
                       | {"providers"}):
        row = local.get(name)
        if not isinstance(row, dict):
            continue
        for sub in [s for s, v in row.items()
                    if isinstance(v, dict) and not v]:
            row.pop(sub)
        if not row:
            local.pop(name, None)
    path = cfg.paths.local_config
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(local_header() + dump_toml(local), encoding="utf-8",
                    newline="\n")
    return {"path": str(path), "section": section, "key": key,
            "removed": before, "layer": "local.toml"}
