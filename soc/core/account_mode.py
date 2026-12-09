"""Single source of truth for the Facebook account mode (A or C).

Copy this module into `soc/core/` (social-core) and into the per-platform
scraper package, or ship it as a tiny shared dependency. Stdlib only: it
imports nothing from either repo, so both sides can validate the same fact
with the same code.

Why a module and not two config keys
------------------------------------
The mode decides *who owns the browser*. If the core and the scraper each
declared it, a deployment could run mode A in one process and mode C in the
other, and the first symptom would be a second Chromium identity on the
account. So the value is read from exactly one place:

    [platform]
    id = "facebook"
    account_mode = "A"        # A | C, default A

The scraper reads the same `config.toml` (via --config / SOC_CONFIG); its
`params.yaml` deliberately has no `account-mode` key, and an unknown key there
is already a hard error. The scraper publishes the *effective* mode into its
DB `meta.account_mode` for drift detection; that is a report, not a second
source.

Mode A — split read profile (default)
-------------------------------------
    writer profile: <state>/profiles/<identity>
    reader profile: <state>/profiles/<identity>-read
    browser owner:  the scraper process (cron / one-shot run)
    serialization:  <reader profile>.lock, acquired before launch

One account, two persistent browser identities. The writer's aged profile is
never opened by the reader. The read profile needs its own one-time human
login, and the lock is what stops two read processes from doubling the tempo.

Mode C — one browser owner
--------------------------
    writer profile == reader profile: <state>/profiles/<identity>
    browser owner: the core process (facebook step / watch)
    serialization: the core's existing round lock (state/.lock)

The scraper does not launch its own browser. Its read functions run in the
core process and share the one `BrowserSession`; the core's `BrowserReader`
and `BrowserWriter` must share it too (see `session_registry.py`). This is the
strongest fingerprint consistency and the lowest checkpoint blast radius, at
the cost of coupling read tempo to the writer's process.

The selector is exactly two modes. There is no cookie handoff and no third
"disposable read-only account" mode: a read-only account is mode A with a
different `[[account]]` row, which is a deployment choice, not a mode.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

MODES = ("A", "C")
DEFAULT_MODE = "A"


class ModeError(ValueError):
    """A configuration that cannot be resolved without guessing."""


@dataclass(frozen=True)
class AccountPlan:
    """The resolved answer to "who owns which browser profile?"."""

    mode: str
    identity: str
    write_profile: Path
    read_profile: Path
    read_lock: Path
    shared_browser: bool
    browser_owner: str          # "scraper" | "core"
    source: str                 # "config" | "default"

    @property
    def same_profile(self) -> bool:
        return self.read_profile == self.write_profile

    def as_dict(self) -> dict:
        """JSON-safe shape for health rows, logs and DB meta."""
        return {
            "mode": self.mode,
            "identity": self.identity,
            "write_profile": str(self.write_profile),
            "read_profile": str(self.read_profile),
            "read_lock": str(self.read_lock),
            "shared_browser": self.shared_browser,
            "browser_owner": self.browser_owner,
            "source": self.source,
        }


def _safe_identity(identity: str) -> str:
    s = (identity or "").strip()
    if not s:
        raise ModeError("identity is empty: set [identity] or [[account]] id")
    if s in (".", "..") or any(ch in s for ch in '\\/:*?"<>|'):
        raise ModeError(
            f"identity {identity!r} is not a safe path segment "
            f"(it becomes a profile directory name)")
    return s


def _as_path(value, field: str) -> Path:
    try:
        return Path(value).expanduser()
    except TypeError as e:
        raise ModeError(f"{field} must be a path, got {type(value).__name__}") from e


def resolve(
    mode_raw,
    *,
    state_root,
    identity,
    write_profile=None,
    read_profile=None,
    source=None,
) -> AccountPlan:
    """Resolve the mode into concrete paths.

    `mode_raw` is the raw `[platform] account_mode` value. `None` means the
    key was absent, which is the documented default (A), not an error.

    `write_profile` / `read_profile` are the optional per-account overrides
    (`[[account]] user_data_dir` and `read_profile_dir`). Mode C refuses a
    different read profile: sharing one browser is the whole point.
    """
    if mode_raw is None:
        mode_raw, source = DEFAULT_MODE, source or "default"
    if not isinstance(mode_raw, str):
        raise ModeError(
            f"account_mode must be a string (A or C), "
            f"got {type(mode_raw).__name__}")
    mode = mode_raw.strip().upper()
    if mode not in MODES:
        raise ModeError(
            f"account_mode must be one of {MODES}, got {mode_raw!r}")

    ident = _safe_identity(identity)
    root = _as_path(state_root, "state_root")
    write = (_as_path(write_profile, "write_profile") if write_profile
             else root / "profiles" / ident)

    if mode == "A":
        read = (_as_path(read_profile, "read_profile") if read_profile
                else write.with_name(write.name + "-read"))
        if read == write:
            raise ModeError(
                "mode A needs two different profiles, but read == write "
                f"({read}); use mode C if one profile is intended")
        lock = read.with_name(read.name + ".lock")
        return AccountPlan(
            mode=mode, identity=ident, write_profile=write,
            read_profile=read, read_lock=lock, shared_browser=False,
            browser_owner="scraper", source=source or "config")

    # mode C
    if read_profile is not None:
        given = _as_path(read_profile, "read_profile")
        if given != write:
            raise ModeError(
                "mode C shares the writer's browser, so read_profile must "
                f"equal write_profile ({write}), got {given}")
    lock = root / ".lock"       # the core's existing round lock
    return AccountPlan(
        mode=mode, identity=ident, write_profile=write,
        read_profile=write, read_lock=lock, shared_browser=True,
        browser_owner="core", source=source or "config")


def from_config(platform, *, state_root, identity, **kwargs) -> AccountPlan:
    """Resolve from a parsed `[platform]` table (tomllib / dict).

    The only key this module reads is `account_mode`; everything else in the
    table belongs to the caller. An unknown mode value is a hard error, never
    a fallback to A: a deployment that asked for C must not silently become a
    second browser identity.
    """
    table = platform or {}
    if not isinstance(table, dict):
        raise ModeError(f"[platform] must be a table, got {type(table).__name__}")
    raw = table.get("account_mode")
    return resolve(
        raw, state_root=state_root, identity=identity,
        source="config" if raw is not None else "default", **kwargs)


def resolve_for(cfg, mode_raw):
    """Resolve a mode against a loaded `Config`.

    One place reads the per-account overrides (`[[account]] user_data_dir`
    and `read_profile_dir`), so the loader and the `mode` verb cannot drift:
    a relative `read_profile_dir` is taken relative to the state root, the
    same rule `Config.identity_cfg` applies.
    """
    ident = cfg.identity_cfg(cfg.identity)
    read = ident.get("read_profile_dir")
    if read and not Path(str(read)).is_absolute():
        read = Path(cfg.paths.state) / str(read)
    return resolve(mode_raw, state_root=cfg.paths.state,
                   identity=cfg.identity,
                   write_profile=ident.get("user_data_dir"),
                   read_profile=read)


def check_meta(plan: AccountPlan, meta) -> list:
    """Compare a scraper DB's `meta` with the resolved plan.

    Returns a list of problems (empty = consistent). `meta` is the dict the
    scraper publishes; only the fields below are read. A missing field is a
    problem, not a zero: an old scraper cannot prove which mode it ran, so
    the core must not assume.
    """
    problems = []
    meta = meta or {}
    got_mode = str(meta.get("account_mode") or "").strip().upper()
    if not got_mode:
        problems.append("meta.account_mode is missing: the scraper predates "
                        "the mode contract, or the DB is not the scraper's")
    elif got_mode != plan.mode:
        problems.append(
            f"mode drift: core config says {plan.mode}, scraper DB says "
            f"{got_mode} — refusing to read a browser identity the config "
            f"does not own")
    got_ident = str(meta.get("identity") or "").strip()
    if not got_ident:
        problems.append("meta.identity is missing")
    elif got_ident != plan.identity:
        problems.append(
            f"identity drift: core config says {plan.identity!r}, scraper DB "
            f"says {got_ident!r}")
    return problems


# ------------------------------------------------ the profile-existence question
#
# One owner, three readers. `doctor`'s mode-A note, the `login --check` answer
# and the merged reader's `health().profile_ok` all want the same filesystem
# fact: does a real persistent Chromium identity exist in that directory? Before
# this section each of them re-derived it — `doctor.py` asked `read_p.exists()`,
# `soc/platforms/facebook/browser/__init__.py:170` asked
# `profile_dir.glob("Default*")`, `read/scraper/db_reader.py` asked
# `(read / "Default").exists()` — so three surfaces could disagree about one
# profile while all three were "right". `read_profile_state()` is that one
# answer, and it lives *here* because this module is the only place that knows
# which directory the read profile is, and it is stdlib-only by design (see the
# module docstring): the core's doctor, the core's verb and the scraper-side
# reader can all call it without either repo importing the other.
#
# Why a `Default/` directory is the evidence, and a cookie file is not.
# `launch_persistent_context(user_data_dir=...)` writes the identity that
# survives a reboot — cookies, localStorage, the `datr` device cookie — under
# `<user_data_dir>/Default/`. A bare directory means somebody made a folder; a
# `storage_state` JSON with cookies means a *cookie copy* happened, which hands
# over one credential today instead of keeping a browser identity alive (the
# merged scraper's `sites/base.py:save_session()` writes exactly such a file).
# So `logged_in` is the marker, `cookie_only` names what the operator actually
# has, and no surface gets to call a copied cookie file a persistent profile.
#
# Everything below is filesystem-only: it never launches a browser, never opens
# the profile (Chromium's own `SingletonLock` in the user-data-dir is what stops
# a second process from a profile another one has open), and never reads a
# cookie value. That is what makes it safe to ask from the middle of a round.

#: A Playwright state file that belongs to one profile lives beside it, named
#: after it — `<user_data_dir>.storage_state.json`. This is the tree's
#: convention for the copy case, stated here so the check and the writer of the
#: file cannot drift into two different names.
COOKIE_SUFFIX = ".storage_state.json"

#: The older spelling: a state file left *inside* the profile directory.
COOKIE_NAME_INSIDE = "storage_state.json"


def _plan_view(plan) -> dict:
    """`AccountPlan.as_dict()` for a plan, a plan-shaped dict, or a stand-in.

    The `Config` carries `account_plan` as a plain dict (`config.py:652`), the
    scraper's reader holds an `AccountPlan`, and a test may hand either. One
    normaliser is the point: doctor and the reader must not be able to disagree
    about the shape of the same fact, which is how two answers to one question
    start out wrong in the first place.
    """
    if isinstance(plan, AccountPlan):
        return plan.as_dict()
    if callable(getattr(plan, "as_dict", None)):
        return dict(plan.as_dict() or {})
    if isinstance(plan, dict):
        return dict(plan)
    raise ModeError(f"cannot read an account plan from "
                    f"{type(plan).__name__}: need an AccountPlan or its dict")


def _mode_of(view: dict) -> str:
    mode = str(view.get("mode") or "").strip().upper()
    if mode not in MODES:
        raise ModeError(f"account mode {view.get('mode')!r} is not one of "
                        f"{MODES}: resolve the plan before asking about a "
                        f"profile")
    return mode


def cookie_file_for(profile) -> Path:
    """The cookie-handoff file that belongs to `profile` (see COOKIE_SUFFIX)."""
    return Path(str(Path(str(profile or ""))) + COOKIE_SUFFIX)


def _has_entries(path: Path) -> bool:
    try:
        return next(path.iterdir(), None) is not None
    except OSError:
        return False


def _cookies_in(path) -> bool:
    """Does this path parse as a state file that carries cookies?

    Deliberately *not* a login check: which cookie names mean "logged in" is one
    platform's knowledge (the scraper keeps that list as `login_cookies`), and
    this module is platform-blind on purpose. "A file of cookies is present" is
    all the filesystem can show, and that is exactly what `cookie_only` claims.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    cookies = data.get("cookies") if isinstance(data, dict) else None
    return isinstance(cookies, list) and bool(cookies)


def profile_marker(profile) -> str:
    """The Chromium profile directory inside a user-data-dir, or "".

    The same evidence `soc/platforms/facebook/browser/__init__.py:170` used to
    derive on its own, in one place now. `Default` is what a persistent context
    writes; the glob keeps a cloned or numbered variant (`Default 2`) answering
    the same question the same way instead of reporting a logged-in profile as
    absent.
    """
    p = Path(str(profile or ""))
    if not p.is_dir():
        return ""
    if (p / "Default").is_dir():
        return "Default"
    try:
        hits = sorted(x.name for x in p.glob("Default*") if x.is_dir())
    except OSError:
        hits = []
    return hits[0] if hits else ""


def profile_state(profile, *, cookie_file=None) -> dict:
    """What the filesystem says about one persistent browser profile.

    `logged_in` means a Chromium identity directory exists in it. `cookie_only`
    means the only sign of a session is a copied state file, which is a
    credential handoff rather than a profile — the distinction Task A1 exists
    to keep. Nothing here opens the profile or starts a browser.
    """
    p = Path(str(profile or ""))
    present = p.is_dir()
    marker = profile_marker(p)
    empty = present and not _has_entries(p)
    cpath = Path(str(cookie_file)) if cookie_file else cookie_file_for(p)
    if cookie_file is None:
        inside = p / COOKIE_NAME_INSIDE
        if not cpath.is_file() and inside.is_file():
            cpath = inside
    file_present = cpath.is_file()
    cookies_present = bool(file_present and _cookies_in(cpath))
    cookie_only = bool(not marker and cookies_present)

    if marker:
        why = f"a persistent Chromium identity is here ({marker}/)"
    elif cookie_only:
        why = (f"only a copied state file ({cpath.name}) carries cookies: a "
               f"credential handoff, not a persistent profile")
    elif present:
        why = ("the directory exists but holds no Chromium profile"
               + (" (it is empty)" if empty else ""))
    else:
        why = "no profile directory here yet"
    return {"profile": str(p), "present": present, "empty": empty,
            "marker": marker, "logged_in": bool(marker),
            "cookie_file": str(cpath), "cookie_file_present": file_present,
            "cookies_present": cookies_present, "cookie_only": cookie_only,
            "why": why}


def _profile_answer(plan, which: str) -> dict:
    """The mode-aware answer about one side of the plan: "read" or "write".

    `usable` is the field a caller acts on, and the two modes answer it
    differently on purpose:

      * mode A: the read profile is its own browser identity, so it is usable
        when it holds a persistent one (`Default/`); nothing else counts.
      * mode C: there is no read profile to be usable — `resolve` folds read
        onto write, and the core's own `_Browser._session` treats the writer's
        existing profile as enough to drive. So `usable` keeps that rule and
        `why` says plainly that there is no second login to do.
    """
    if which not in ("read", "write"):
        raise ModeError(f"which profile was asked about? {which!r} is neither "
                        f'"read" nor "write"')
    view = _plan_view(plan)
    mode = _mode_of(view)
    key = f"{which}_profile"
    target = view.get(key) or view.get("write_profile")
    if not target:
        raise ModeError(f"the account plan has no {key}: resolve it before "
                        f"asking whether the profile is there")
    st = profile_state(target)
    separate = mode == "A"
    st["usable"] = st["logged_in"] if (which == "write" or separate) \
        else st["present"]
    st.update({"mode": mode,
               "identity": str(view.get("identity") or ""),
               "source": str(view.get("source") or ""),
               "which": which,
               "separate_read_profile": separate,
               "read_profile": str(view.get("read_profile") or ""),
               "write_profile": str(view.get("write_profile") or "")})
    if which == "read":
        if not separate:
            st["why"] = (f"mode C has no read profile of its own: read == "
                         f"write ({st['write_profile']}), and the core owns "
                         f"that one browser — there is nothing extra to log "
                         f"in")
        elif not st["logged_in"]:
            st["why"] = st["why"] + ": one headed human login is still owed " \
                                  "to this profile (`@PROG@ login --read`)"
    return st


def read_profile_state(plan) -> dict:
    """Is the read profile there, and is it a real persistent context?

    The single owner of that question. `doctor`'s mode-A row, `login --check`
    and `read/scraper/db_reader.py`'s `profile_ok` all call this rather than
    each re-deriving it from a path of its own.
    """
    return _profile_answer(plan, "read")


def write_profile_state(plan) -> dict:
    """The same question about the writer's profile — `login --check` alone."""
    return _profile_answer(plan, "write")


def doctor_row(plan: AccountPlan) -> dict:
    """The one row both `doctor` and the scraper's health can print."""
    return {
        "ok": True,
        "mode": plan.mode,
        "source": plan.source,
        "browser_owner": plan.browser_owner,
        "shared_browser": plan.shared_browser,
        "read_profile": str(plan.read_profile),
        "write_profile": str(plan.write_profile),
        "read_lock": str(plan.read_lock),
        "invariant": ("read != write + scraper owns the browser"
                      if plan.mode == "A" else
                      "read == write + core owns the browser"),
    }
