"""Cold verbs: everything you do BEFORE the loop, or while deciding to stop
it for a reason the loop cannot see (a celebrity appeared, the scope moved).

They live apart from soc/core/cli.py on purpose: an agent running a round only
ever reads the eight verbs in cli.py, and a 20-verb wall of setup text is
how a round gets derailed into configuration tinkering. All of these write
to the same single state database, so they are safe to run at any time
(including while `facebook watch` holds the round lock — they never send).
"""


from . import (account_mode, dialect, doctor as doctor_mod, notables, packs,
               persona, result)
from .lock import LockHeld
from .providers.base import ReadUnavailable
from .util import die, fmt_table, trunc


# --------------------------------------------------------------------- init
def cmd_init(app, a):
    cfg, st = app.cfg, app.st
    seeded = notables.seed(st, cfg.paths.seed_csv) if a.seed else 0
    pid, _data, _probs = persona.active_persona(cfg, st)
    if not pid and a.preset:
        pid = persona.use(cfg, st, a.preset)["id"]
    bound = cfg.read_provider("feed")
    steps = ["  1. @PROG@ doctor                 # what is missing, in order",
             "  2. @PROG@ login" + ("" if bound == "browser" else
                                 f"   (not needed: [read] feed = {bound}; "
                                 f"tokens come from env vars)"),
             "  3. @PROG@ scope add <url>   # one container you own or joined",
             "  4. @PROG@ persona use <preset>   (@PROG@ persona list)",
             "  5. @PROG@ goal set \"one sentence\"",
             "  6. @PROG@ consent show          # read it, then `@PROG@ consent "
             "grant`:",
             "                               # until somebody agrees, the "
             "deployment",
             "                               # rehearses and nothing gets "
             + packs.nouns()["send_past"],
             "  7. @PROG@ step"]
    one_call = ("     instead of 3-6 in one call: @PROG@ onboard --url <url> "
                "--persona <preset> \\\n       --goal \"...\" --consent "
                "\"what you read\" --live")
    _show(a, {"db": str(cfg.paths.db), "seeded_notables": seeded,
              "persona": pid or "(none)", "config": str(cfg.paths.config),
              "state": str(cfg.paths.state), "read": dict(cfg.read),
              "write": dict(cfg.write),
              "local_layer": str(cfg.paths.local_config),
              "consent": ("required — nothing will be sent until `@PROG@ consent "
                          "grant`" if cfg.consent.get("require", True)
                          else "optional ([consent] require = false)")},
          f"config: {cfg.paths.config}",
          f"state: {cfg.paths.state}",
          f"database ready: {cfg.paths.db}",
          f"notables seeded: {seeded} (from {cfg.paths.seed_csv})",
          f"read bindings:  {dict(cfg.read)}",
          f"write bindings: {dict(cfg.write)}",
          "next:\n" + "\n".join(steps) + "\n" + one_call + "\n"
          f"state is disposable: delete {cfg.paths.state} to start over "
          f"(logins and\nthe consent ledger live there; personas written "
          f"with `@PROG@ persona new --shared`\nlive above every deployment in "
          f"{persona.shared_dir()}). "
          f"{cfg.paths.local_config}\nis the machine-written settings layer: "
          f"`@PROG@ config set` writes it, init does not.")
    return 0


# ------------------------------------------------------------------- doctor
def cmd_doctor(app, a):
    res = doctor_mod.run(app.cfg, app.st, online=a.online, pacer=app.pacer,
                         readers=app.readers, writers=app.writers)
    lines = [f"doctor: {'PASS' if res['ok'] else 'FAIL'} "
             f"(online={res['online']}, {len(res['checks'])} checks, "
             f"{len(res['problems'])} problem(s), "
             f"{len(res['warnings'])} warning(s))"]
    for c in res["checks"]:
        lines.append(f"  {'OK  ' if c['ok'] else 'FAIL'} {c['name']:<24} "
                     f"{c['detail'] or ''}")
    lines += [f"  WARN {w}" for w in res["warnings"]]
    if a.verbose:
        # the notes are true statements that are not alarms: shipped selectors
        # left empty on purpose, a retention setting you may want to change.
        # Putting them in warnings made every fresh box look half-broken.
        lines += [f"  NOTE {n}" for n in res["notes"]]
    lines += [f"  FIX  {p}" for p in res["problems"]]
    if res["setup"]:
        # the punch list: not a restatement of the FIX lines, but the order that
        # unblocks the next step, each with the command that clears it.
        lines.append("  NEXT, in the order that unblocks the next one:")
        for i, item in enumerate(res["setup"], 1):
            lines.append(f"    {i}. {item['why']}")
            lines.append(f"        -> {item['command']}")
    elif res["ok"]:
        lines.append("  nothing is waiting on you: every step of setup is done")
    # ⑤: doctor is the verb that answers "is this deployment healthy", so it is
    # the one place a printed document and an exit code must not be allowed to
    # disagree — and before ⑤ they were two decisions: the payload was printed
    # first, then `return 0/1` was chosen from a different value. Under a wrapping
    # voice that meant `{ok: true}` next to rc 1, which is precisely what an
    # automated caller trusts. The verdict now comes from the same value that sets
    # the number, and the punch list's first line travels as a structured next
    # action rather than only as a sentence (the list itself is still in `data`).
    if res["ok"]:
        verdict = result.ok(
            verb="doctor",
            next_action=result.next_action(
                dialect.prog(), "status",
                why="nothing is waiting on you; this is a health report, not "
                    "an ask"))
    else:
        verdict = result.soft("deployment_broken",
                              f"{len(res['problems'])} problem(s), "
                              f"{len(res['warnings'])} warning(s)",
                              verb="doctor", next_action=_na_first(res))
    _show(a, res, *lines, res=verdict)
    return verdict


def _na_first(res):
    """The punch list's first entry as data, not as a sentence to re-parse.

    `doctor`'s highest-value output is a paste-able command per problem, and ⑤'s
    promise to machine callers is that a next action arrives as fields. The
    leading token is the script the operator would type (`facebook`, or this
    interpreter running `python -m soc.core`), which is not part of the verb, so
    it comes off; `data.setup` still holds the whole list verbatim for a reader
    that wants the commands exactly as they paste.
    """
    if not res.get("setup"):
        return {}
    item = res["setup"][0]
    words = str(item.get("command") or "").split()
    if words and (words[0] in ("facebook", "ptt", "soc") or
                  words[0].replace("\\", "/").rsplit("/", 1)[-1].startswith(
                      "python")):
        words = words[1:]
    if words[:1] == ["-m"]:
        words = words[2:]
    return result.next_action(words[0] if words else dialect.prog(),
                              *words[1:], why=str(item.get("why") or ""))


# -------------------------------------------------------------------- login
# These two verbs are not data-plane verbs: they drive whatever interaction
# this platform offers a human, and they report what that platform's own
# instrument measured. So the pack runs them (M2) and the core only prints,
# which keeps `--json` and the voice's exit codes in force. Before the seam
# the core imported a platform module to run them, and (measured) a PTT
# deployment typing `facebook login` got a Chromium window on facebook.com.
def _pack_verb(name, app, a):
    verb = packs.tool_verbs().get(name)
    if verb is None:
        die(f"`{name}` is not a verb this deployment's pack offers "
            f"(pack: {packs.active_id()}) — this platform reaches the "
            f"site another way; `doctor` lists what it does provide",
            1, reason="usage_verb")
    rep, lines, rc = verb(app, a)
    _show(a, rep, *lines)
    return rc


# --------------------------------------------------------------------- mode
def cmd_mode(app, a):
    """Show, or choose, the Facebook account mode: A or C.

    This is the one verb that exists because two repos were merged: the
    scraper (read side) and the core (write side) can either keep two
    persistent browser profiles (A) or share one browser in one process (C).
    The choice is one key in local.toml, and this verb is the way to make it
    without hand-editing TOML.
    """
    cfg = app.cfg
    hook = getattr(packs.active(), "account_modes", None)
    if not (callable(hook) and tuple(hook())):
        die(f"`mode` is not a choice this deployment's pack offers "
            f"(pack: {packs.active_id()}) — A/C describe the Facebook "
            f"scraper's browser ownership", 1, reason="usage_verb")
    plan = dict(cfg.account_plan or {})
    if not a.mode:
        _show(a, {"mode": cfg.account_mode, "source": plan.get("source", ""),
                  "plan": plan,
                  "invariant": ("read profile != write profile; the scraper "
                                "owns the browser"
                                if cfg.account_mode == account_mode.SPLIT else
                                "read profile == write profile; the core owns "
                                "the browser")},
              f"account mode: {cfg.account_mode}"
              f" ({plan.get('source', 'default')})",
              f"  write profile: {plan.get('write_profile', '?')}",
              f"  read  profile: {plan.get('read_profile', '?')}",
              f"  browser owner: {plan.get('browser_owner', '?')}"
              + ("  (shared session)" if plan.get("shared_browser") else ""),
              "  A = one account, two persistent profiles, scraper owns the "
              "read browser",
              "  C = one account, one browser, core owns it and the reader "
              "shares it",
              "change it: @PROG@ mode A   |   @PROG@ mode C")
        return 0

    want = str(a.mode).strip().upper()
    if want not in account_mode.MODES:
        die(f"account mode must be A or C, got {a.mode!r}", 1,
            reason="usage_argument")

    # Resolve BEFORE writing: a value that cannot be resolved (C with a
    # separate read profile configured, A with read == write) must not be
    # left behind in local.toml for the next process to trip over.
    try:
        new_plan = account_mode.resolve_for(cfg, want)
    except account_mode.ModeError as e:
        die(f"cannot switch to mode {want}: {e}", 1, reason="config_type")

    before = cfg.account_mode
    if want == before and plan.get("source") == "config":
        _show(a, {"mode": before, "unchanged": True, "plan": plan},
              f"account mode is already {before}; nothing written")
        return 0

    written = cfg.update_local("platform", "account_mode", want)
    _show(a, {"before": before, "mode": want, "written": written,
              "plan": new_plan.as_dict(),
              "restart_required": True,
              "read_profile_login_needed": want == account_mode.SPLIT},
          f"account mode: {before} -> {want}",
          f"  written to {written['path']} ([platform] account_mode = \"{want}\")",
          f"  write profile: {new_plan.write_profile}",
          f"  read  profile: {new_plan.read_profile}",
          f"  browser owner: {new_plan.browser_owner}"
          + ("  (shared session)" if new_plan.shared_browser else ""),
          "  takes effect on the next process start: a running `watch` keeps "
          "the mode it started with",
          "  the scraper reports its own mode in meta.account_mode; a "
          "mismatch is a red doctor row, never a silent fallback",
          *(["  one-time human login still needed for the read profile: "
             "`@PROG@ login --read`"]
            if want == account_mode.SPLIT else
            ["  no extra login: mode C reuses the writer's profile"]))
    return 0


def cmd_login(app, a):
    """One-time interactive login — into the writer profile, or (mode A) the read.

    Three paths, and the split is deliberate:

      * plain `@PROG@ login` is unchanged: the pack runs its own interactive
        login and the core only prints (M2).
      * `--read` is the merge's Task A1: a second headed window on the *read*
        profile, so one human login leaves cookies in `<identity>-read` instead
        of copying them there. Whether such a profile exists is the core's own
        answer (`soc/core/account_mode.py`), so mode C is refused HERE, before
        the pack is called: the alternative was a headed Chromium opening for an
        operator who asked a question, which is exactly what the tool-verbs seam
        exists to prevent.
      * `--check` never launches. It answers "is that profile present and a
        real persistent context?" from the filesystem alone, which is the only
        way an agent mid-round, or a cron wrapper, can ask whether the login is
        done without opening a window, taking the round lock, or touching the
        writer's profile.
    """
    if bool(getattr(a, "read", False)):
        _read_profile_gate(app)
    if bool(getattr(a, "check", False)):
        return _login_check(app, a)
    return _pack_verb("login", app, a)


def _read_profile_gate(app):
    """Refuse `--read` where there is no read profile, without touching a browser.

    Returns the resolved read-profile state so the caller does not ask twice.
    Two refusals, in the tree's existing vocabulary (`die`, with the reason the
    neighbouring verbs already use):

      * a pack that declares no A/C modes has no read profile at all, so the
        flag is somebody else's platform (`usage_verb`, as `_pack_verb` says);
      * mode C resolved read == write, so a second login would put a second
        Chromium identity on an account the core is already driving — the mode
        is a fact written in the deployment's own settings, and re-typing the
        command changes nothing (`usage_flag`: the flag is what does not apply).
    """
    hook = getattr(packs.active(), "account_modes", None)
    if not (callable(hook) and tuple(hook())):
        die("`--read` is not a flag this deployment's pack has a read profile "
            f"for (pack: {packs.active_id()}) — A/C describe the merged "
            f"scraper's browser ownership", 1, reason="usage_verb")
    try:
        st = account_mode.read_profile_state(dict(app.cfg.account_plan or {}))
    except account_mode.ModeError as e:
        die(f"cannot answer the read-profile question: {e}", 1,
            reason="config_type")
    if not st["separate_read_profile"]:
        die(f"mode C has no read profile: read == write "
            f"({st['write_profile']}), and the core owns that one browser — "
            f"`@PROG@ login` logs into it, and there is nothing extra to log "
            f"in", 1, reason="usage_flag")
    return st


def _login_check(app, a):
    """`login --check [--read]`: the profile answer, and nothing launched.

    The exit code is the same one the interactive verb already gives for "not
    logged in": rc 2 (`needs_human`), because that is precisely what the answer
    means — a person owes this profile one login. rc 0 means the profile is
    there as a real persistent context and no window is needed. Neither number
    takes the round lock (`state/.lock`), and neither opens a profile.
    """
    cfg = app.cfg
    plan = dict(cfg.account_plan or {})
    want_read = bool(getattr(a, "read", False))
    if want_read:
        st = _read_profile_gate(app)
    else:
        st = account_mode.write_profile_state(plan)
    step = ["login", "--read"] if want_read else ["login"]
    na = ({} if st["usable"] else
          result.next_action(dialect.prog(), *step,
                             why="one headed human login puts a persistent "
                                 "profile here"))
    data = {"check": True, "launched": False, "which": st["which"],
            "mode": st["mode"], "source": st["source"],
            "identity": st["identity"], "profile": st["profile"],
            "read_profile": st["read_profile"],
            "write_profile": st["write_profile"],
            "separate_read_profile": st["separate_read_profile"],
            "present": st["present"], "empty": st["empty"],
            "marker": st["marker"], "logged_in": st["logged_in"],
            "usable": st["usable"], "cookie_file": st["cookie_file"],
            "cookies_present": st["cookies_present"],
            "cookie_only": st["cookie_only"], "why": st["why"],
            "round_lock": str(cfg.paths.lock), "round_lock_taken": False}
    lines = [f"login --check: no browser was launched",
             f"  account mode: {st['mode']} ({st['source']}) — "
             f"{'the read profile is its own browser identity' if st['separate_read_profile'] else 'no separate read profile: read == write'}",
             f"  asked about: {st['which']} profile  {st['profile']}",
             f"  write profile: {st['write_profile']}",
             f"  persistent context: {'yes (' + st['marker'] + '/)' if st['logged_in'] else 'no'}",
             f"  what the filesystem shows: {st['why']}"]
    if st["cookie_only"]:
        # The Task A1 distinction, said out loud where it can be acted on: a
        # cookie copy reads as "we have a session" to everything that only
        # looks for a file, and is not a persistent profile.
        lines.append(f"  a copied state file is present at {st['cookie_file']} "
                     f"— that is a credential handoff, not the persistent "
                     f"profile the reader needs")
    lines.append("  nothing needed: this profile is ready" if st["usable"] else
                 f"  next: @PROG@ {' '.join(step)}   # one headed window, you "
                 f"press Enter when done")
    if want_read:
        lines.append(f"  the round lock ({cfg.paths.lock}) was not taken and "
                     f"the writer's profile was not opened: a round can keep "
                     f"running while you answer this")
    verdict = (result.ok(verb="login", data=data, reason="done") if st["usable"]
               else result.needs_human(f"the {st['which']} profile at "
                                       f"{st['profile']} is not logged in yet",
                                       reason="needs_human",
                                       next_action=na))
    _show(a, data, *lines, res=verdict)
    return verdict


def cmd_x_probe(app, a):
    return _pack_verb("x-probe", app, a)


# -------------------------------------------------------------------- scope
def cmd_scope(app, a):
    st = app.st
    if a.action == "add":
        try:
            cid, created = st.add_container(a.url, kind=a.kind,
                                            membership=a.membership,
                                            risk=a.risk, note=a.note)
        except ValueError as e:
            die(str(e) + " — the scope holds containers (groups, pages, "
                         "profiles), not permalinks or one-off posts", 1)
        c = st.container(cid)
        _show(a, {"id": cid, "created": created, "container": c},
              f"{'added' if created else 'updated'} container #{cid}: "
              f"{c['key']} [{c['kind']}] — patrols start on the next round",
              f"  key {c['key']} is what the send guard checks before every "
              f"click")
        return 0
    if a.action == "list":
        rows = [{"id": c["id"], "key": c["key"], "kind": c["kind"],
                 "enabled": bool(c["enabled"]), "risk": c["risk"],
                 "topic": c.get("topic") or "",
                 "tags": ", ".join(c.get("tags") or []),
                 "confidence": c.get("confidence") or 0.0,
                 "note": c["note"],
                 "last_rows": c["last_rows"], "last_error": c["last_error"],
                 "url": c["url"]} for c in st.containers(enabled_only=False)]
        lines = [fmt_table([{"id": r["id"], "key": r["key"],
                             "kind": r["kind"],
                             "on": "y" if r["enabled"] else "n",
                             "risk": r["risk"],
                             "topic": trunc(r["topic"], 20),
                             "tags": trunc(r["tags"], 24),
                             "rows": r["last_rows"],
                             "error": trunc(r["last_error"] or "", 30)}
                            for r in rows])
                 or "(scope is empty — nothing will be patrolled)"]
        # the note is why the operator flagged a container ("contentious",
        # "only answer questions"); showing risk without the reason makes the
        # table look arbitrary a week later. These lines join the HUMAN output
        # only: printing after `_show` would corrupt `--json`.
        lines += [f"  #{r['id']} note: {trunc(r['note'], 70)}"
                  for r in rows if r["note"]]
        _show(a, {"scope": rows}, *lines)
        return 0
    if a.action in ("on", "off"):
        if not st.container(a.id):
            die(f"no container {a.id}", 1, reason="not_found")
        st.set_container_enabled(a.id, a.action == "on")
        effect = ("patrolling again next round" if a.action == "on"
                  else "stopped patrolling (the scope guard still covers "
                       "it: queued drafts for it can still be sent)")
        _show(a, {"id": a.id, "enabled": a.action == "on"},
              f"container {a.id} {effect}")
        return 0
    if a.action == "risk":
        if not st.container(a.id):
            die(f"no container {a.id}", 1, reason="not_found")
        st.set_container_risk(a.id, a.level)
        effect = ("every draft it produces needs approval"
                  if a.level == "high" else "normal gate rules")
        _show(a, {"id": a.id, "risk": a.level},
              f"container {a.id} risk={a.level} ({effect})")
        return 0
    if a.action == "discover":
        spec = {"plan": dict(app.cfg.account_plan or {}),
                "identity_cfg": app.cfg.identity_cfg(app.cfg.identity),
                "headed": bool(a.headed),
                "pack": packs.active()}
        try:
            got = packs.discover_containers(spec)
        except LockHeld as e:
            die(str(e), 1, reason="precondition")
        except ReadUnavailable as e:
            die(str(e), 2, reason="needs_human")
        if got is None:
            die(f"this deployment's pack ({packs.active_id()}) cannot "
                f"discover containers: it declares no discover_containers",
                1, reason="usage_verb")
        # The pack answers {found, errors} (per-source failures ride along
        # without discarding the other source's candidates); a bare list
        # is the older shape and still accepted.
        if isinstance(got, dict):
            found = got.get("found") or []
            source_errors = got.get("errors") or []
        else:
            found, source_errors = got, []
        applied = []
        if a.apply:
            for c in found:
                try:
                    cid, created = st.add_container(
                        c["url"], kind=c["kind"], membership=c["membership"],
                        note=f"discovered on {c['found_on']}")
                    applied.append({"id": cid, "created": created,
                                    "key": c["key"]})
                except ValueError as e:
                    applied.append({"key": c["key"], "error": str(e)})
        # Fixed presentation (docs/deploy.md 呈現規格): the human table is
        # name / kind / source / url, in that order, for every deployment —
        # agents relay it as a markdown table with the same columns instead
        # of paraphrasing into a sentence list, so every user's scan of a
        # discover result looks the same. `found_on` is the source the
        # candidate came from; `membership` says the same thing in the
        # scope vocabulary and stays in --json only.
        table = [{"name": trunc(c["name"], 36), "kind": c["kind"],
                  "found_on": c.get("found_on") or "",
                  "url": c["url"], "key": c["key"]}
                 for c in found]
        lines = [fmt_table(table) or
                 "(nothing found: is the profile logged in, and are the lists "
                 "still where the pack looks?)"]
        for err in source_errors:
            lines.append(
                f"warning: the {err.get('source')} list could not be read "
                f"({err.get('error')}); continuing with the other "
                f"source(s) — add those containers manually if needed")
        if a.apply:
            added = sum(1 for x in applied if x.get("created"))
            lines.append(f"scope: {added} added, {len(applied) - added} "
                         f"already there or refused")
        else:
            lines.append("nothing written: `@PROG@ scope discover --apply` "
                         "adds them (scope is your decision)")
        _show(a, {"found": found, "applied": applied,
                  "source_errors": source_errors}, *lines)
        return 0
    if a.action == "remove":
        c = st.container(a.id)
        if not c:
            die(f"no container {a.id}", 1, reason="not_found")
        # Refuse while live work still points at this container: deleting
        # the allow-list row under a queued send or an open order would
        # orphan it (the send guard would then refuse it at drain time
        # for a reason the queue cannot show). History rows stay either
        # way; this only protects work that has not finished yet.
        blockers = []
        open_orders = [o for o in st.orders(status="open", limit=1000)
                       if (st.event(o["event_id"]) or {}).get("container_id")
                       == a.id]
        if open_orders:
            blockers.append(f"{len(open_orders)} open work order(s)")
        pending = [d for d in st.drafts(status="pending", limit=1000)
                   if (st.event(d["event_id"]) or {}).get("container_id")
                   == a.id]
        if pending:
            blockers.append(f"{len(pending)} pending draft(s)")
        queued = [x for x in app.store.list_actions(
            app.cfg.identity,
            statuses=["queued", "retrying", "scheduled", "running"],
            limit=1000)
            if (x.payload or {}).get("container") == c["key"]]
        if queued:
            blockers.append(f"{len(queued)} queued action(s)")
        if blockers:
            die(f"container {a.id} ({c['key']}) still has live work: "
                + ", ".join(blockers)
                + " — finish or reject those first, or use "
                  "`@PROG@ scope off` to stop patrolling without deleting",
                1, reason="precondition")
        st.delete_container(a.id)
        _show(a, {"id": a.id, "key": c["key"], "removed": True},
              f"removed container {a.id} ({c['key']}): patrols stop; "
              f"history (events, orders, drafts) is kept for trace")
        return 0
    if a.action == "classify":
        c = st.container(a.id)
        if not c:
            die(f"no container {a.id}", 1, reason="not_found")
        try:
            got = st.set_container_notes(c["key"], topic=a.topic, tags=a.tag,
                                         confidence=a.confidence,
                                         source="scope classify")
        except ValueError as e:
            die(str(e), 1, reason="usage_argument")
        _show(a, {"id": a.id, "key": c["key"], **got},
              f"container {a.id} ({c['key']}): topic={got['topic']!r} "
              f"tags={got['tags']} confidence={got['confidence']:g}")
        return 0
    # `unknown <what> action` is the one family where the reason is certain
    # without parsing the message: the verb exists and the sub-command does not,
    # which is "you asked wrong" in every platform's language. facebook still answers 1
    # — its table says that is what a bad argument is — and a second platform's
    # dialect answers its own number instead of inheriting facebook's habit.
    die(f"unknown scope action {a.action}", 1, reason="usage_argument")


# ------------------------------------------------------------------- persona
def cmd_persona(app, a):
    cfg, st = app.cfg, app.st
    if a.action == "list":
        rows = persona.list_presets(cfg)
        act = st.kv_get("persona")
        _show(a, {"personas": rows, "active": act,
                  "shared_dir": str(persona.shared_dir())},
              fmt_table([{"*": "*" if r["id"] == act else "", "id": r["id"],
                          "name": r["name"], "archetype": r["archetype"],
                          "source": r["source"]}
                         for r in rows]) or "(no personas available)")
        return 0
    if a.action == "use":
        row = persona.use(cfg, st, a.id)
        _show(a, {"persona": row["id"], "goal": ""},
              f"persona is now {row['id']} ({row['name']}); the old goal was "
              f"cleared — set the new one with `@PROG@ goal set \"...\"`")
        return 0
    if a.action == "show":
        pid, data, problems = persona.active_persona(cfg, st)
        row = persona.resolve_preset(cfg, pid) if pid else None
        source = persona.source_of(row) if row else "(none)"
        _show(a, {"id": pid, "data": data, "problems": problems,
                  "goal": st.kv_get("goal"), "source": source},
              f"persona {pid or '(none)'}"
              + (f": {persona.brief(data)}" if data else ""),
              f"source: {source}",
              f"file: {row['preset'] if row else '(none)'}",
              f"goal: {st.kv_get('goal') or (data or {}).get('goal') or '(unset)'}",
              *[f"problem: {p}" for p in problems],
              *([f"personality: {trunc(data.get('personality') or '', 400)}",
                 f"voice: {data.get('voice') or '(default)'}",
                 f"anti-tells: {data.get('anti_tells') or '(none)'}",
                 f"taboo: {data.get('taboo') or '(none)'}",
                 f"sample lines: {len(data.get('sample_lines') or [])}"]
                if data else []))
        return 0 if data and not problems else 1
    if a.action == "new":
        fields = {"name": a.name or a.id, "archetype": a.archetype or "",
                  "personality": a.personality or "", "goal": a.goal or "",
                  "taboo": a.taboo or [], "sample_lines": a.sample or [],
                  "voice": dict(kv.split("=", 1) for kv in (a.voice or [])
                                if "=" in kv)}
        shared = bool(getattr(a, "shared", False))
        path = (persona.shared_persona_path(a.id) if shared
                else cfg.paths.state / "personas" / f"{a.id}.toml")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            persona.write_persona(path, fields)
            data = persona.load_persona(path)
            bad = persona.validate_persona(data)
        except (OSError, ValueError) as e:
            die(f"cannot write persona: {e}", 1)
        if bad:
            die(f"persona {a.id} is incomplete: {bad} "
                f"(name, personality and goal are required)", 1)
        if a.use:
            persona.use(cfg, st, a.id)
        where = ("shared with every deployment on this machine"
                 if shared else f"local to {cfg.paths.state}")
        _show(a, {"id": a.id, "path": str(path), "problems": bad,
                  "source": "shared" if shared else "custom"},
              f"wrote {path} ({where})"
              + (f"; persona is now {a.id}" if a.use
                 else f"\n  activate it with `@PROG@ persona use {a.id}`"))
        return 0
    if a.action == "style":
        texts = [d["text"] for d in st.drafts(status="sent", limit=a.limit)
                 if (d.get("text") or "").strip()]
        _pid, pdata, _p = persona.active_persona(cfg, st)
        texts += [str(x) for x in ((pdata or {}).get("sample_lines") or [])]
        if len(texts) < 3:
            die(f"only {len(texts)} lines of your own text on record: send a "
                f"few replies first, or put sample_lines in the persona", 1)
        from .shared.humanizer import style_profile
        prof = style_profile.analyze(texts)
        style_profile.save(prof, str(cfg.paths.style_profile(cfg.identity)))
        prompt = style_profile.to_prompt(prof)
        _show(a, {"samples": len(texts), "profile": prof, "prompt": prompt},
              f"learned a voice profile from {len(texts)} of your own lines "
              f"-> {cfg.paths.style_profile(cfg.identity)}",
              "it goes into every generation prompt from now on:",
              prompt or "(empty profile)")
        return 0
    die(f"unknown persona action {a.action}", 1, reason="usage_argument")


def cmd_goal(app, a):
    cfg, st = app.cfg, app.st
    if a.action == "set":
        persona.set_goal(st, a.text)
    pid = st.kv_get("persona")
    row = persona.resolve_preset(cfg, pid) if pid else None
    source = persona.source_of(row) if row else "(none)"
    # The override is this deployment's; the persona's own goal stays in the
    # file it came from. Saying so is what makes a shared persona safe to use:
    # a goal written here cannot silently rewrite a neighbour's brief.
    _show(a, {"goal": st.kv_get("goal"), "persona": pid,
              "persona_source": source},
          f"goal: {st.kv_get('goal') or '(unset)'} "
          f"(persona {pid or '(none)'}, {source})",
          "the goal is this deployment's override; the persona file keeps "
          "its own goal")
    return 0


# ------------------------------------------------------------------ notables
def cmd_notable(app, a):
    st = app.st
    if a.action == "check":
        status, row = notables.check(st, a.name)
        _show(a, {"name": a.name, "status": status, "row": row},
              f"{a.name}: {status}"
              + (f" ({row.get('category') or ''}) "
                 f"{trunc(row.get('evidence') or '', 120)}" if row
                 else " — nobody has researched them; a triage order about "
                      "them will refuse to auto-send until you do"),
              "" if status not in notables.CONFIRMED else
              "  -> verdict is forced to manual while this entry stands")
        return 0
    if a.action == "upsert":
        try:
            nid = notables.upsert(st, a.name, a.status, url=a.url,
                                  category=a.category,
                                  confidence=a.confidence,
                                  evidence=a.evidence)
        except ValueError as e:
            die(str(e), 1)
        _show(a, {"id": nid, "name": a.name, "status": a.status},
              f"{a.name} -> {a.status} (record #{nid})",
              "  a confirmed notable forces verdict manual on every future "
              "event by them — that is the point of the table")
        return 0
    if a.action == "list":
        rows = st.notables(stale_d=a.stale_d, limit=a.limit)
        _show(a, {"notables": rows},
              fmt_table([{"id": r["id"], "name": r["name"],
                          "status": r["status"], "category": r["category"],
                          "conf": r["confidence"],
                          "evidence": trunc(r["evidence"] or "", 40)}
                         for r in rows]) or "(no notables — the seed table "
                                            "is empty or --stale-d filtered "
                                            "everything)")
        return 0
    if a.action == "seed":
        n = notables.seed(st, a.path or app.cfg.paths.seed_csv)
        _show(a, {"seeded": n}, f"seeded/refreshed {n} row(s)")
        return 0
    if a.action == "delete":
        removed = st.delete_notable(name=a.name)
        if not removed:
            die(f"no notable named {a.name}", 1, reason="not_found")
        _show(a, {"deleted": a.name, "rows": removed},
              f"deleted {a.name} — their next event can auto-send again")
        return 0
    if a.action == "merge":
        kept = st.merge_notables(a.from_id, a.into_id, a.evidence)
        if not kept:
            die(f"merge needs two existing, different record ids "
                f"(#{a.from_id} -> #{a.into_id}); `@PROG@ notable list` shows "
                f"them", 1, reason="usage_argument")
        _show(a, {"merged": [a.from_id, a.into_id], "kept": kept},
              f"merged #{a.from_id} into #{kept} (one name, one record: "
              f"FB gives a person several display names)")
        return 0
    if a.action == "export":
        got = st.export_notables(a.path, status=a.status or "")
        _show(a, got,
              f"wrote {got['rows']} {got['format']} row(s) to {got['path']}",
              "  the header matches data/notables_seed.csv, so you can edit it "
              "in a spreadsheet and `@PROG@ notable import` it back without "
              "losing the evidence column — which is how the seed lost it in "
              "the first place")
        return 0
    if a.action == "import":
        got = st.import_notables(a.path)
        lines = [f"{got['path']}: {got['total']} row(s) — {got['added']} new, "
                 f"{got['updated']} updated, {got['unchanged']} already like "
                 f"this",
                 "  an import never deletes anything: `@PROG@ notable delete` and "
                 "`merge` are decisions, not a side effect of a file"]
        for why in (got["bad"] or [])[:10]:
            lines.append(f"  refused: {why}")
        _show(a, got, *lines)
        return 0 if not got["bad"] else 1
    if a.action == "suggest":
        import time as _time
        since = _time.time() - max(1, int(a.days)) * 86400.0
        rows = [r for r in st.author_stats(since_s=since, limit=a.limit,
                                           hide_known=not a.include_known)
                if r["events"] >= a.min_hits]
        _show(a, {"since_days": a.days, "min_hits": a.min_hits,
                  "candidates": rows,
                  "note": "the tool counts and quotes; you decide"},
              f"{len(rows)} author(s) seen >= {a.min_hits} time(s) in the last "
              f"{a.days}d" + ("" if a.include_known else " "
                               "(entries already in the table are hidden; "
                               "--include-known shows them)"),
              fmt_table([{"name": trunc(r["author"] or r["author_norm"], 22),
                          "times": r["events"], "containers": r["containers"],
                          "first": r["first_seen"], "last": r["last_seen"],
                          "they_said": trunc(r["sample"], 40)}
                         for r in rows])
              or "(nobody shows up that often — your scope may be new, or the "
                 "window is too short: `@PROG@ notable suggest --days 90`)",
              *(f"  if they are somebody: @PROG@ notable upsert "
                 f"\"{trunc(r['author'] or r['author_norm'], 30)}\" "
                f"--status watch --evidence \"seen {r['events']}x in "
                f"{r['containers']} container(s) over the last {a.days}d\""
                for r in rows[:6]),
              "  the tool only counted and quoted: whether that person is a public "
              "figure is your call, and only `--status notable/public_person"
              "` with evidence forces a manual verdict")
        return 0
    die(f"unknown notable action {a.action}", 1, reason="usage_argument")


# ------------------------------------------------------------------ registry
_show = dialect.show
# One printer for the whole CLI, and the name kept as an alias rather than as a
# copy. The comment above this used to read "importing it rather than copying it
# is the point — a second copy is how the two halves of the CLI stop agreeing
# about what --json means", and it was right: there were three copies, and ⑤
# crossed them with three output voices. `tests/test_core_result.py` now asserts
# that `cli._show`, `verbs_setup._show` and `dialect.show` are the same object,
# which is what makes that comment true instead of aspirational.


def register(sub, common):
    """Add the cold verbs to the top-level subparser."""
    def v(name, fn, help_txt, *flags):
        p = sub.add_parser(name, parents=[common], help=help_txt)
        for flag in flags:
            # normalise the shapes used below: (name, spec),
            # ((name, spec),) and (positional_name,)
            if isinstance(flag, str):
                flag = (flag, {})
            elif len(flag) == 1:
                inner = flag[0]
                while isinstance(inner, tuple) and len(inner) == 1:
                    inner = inner[0]
                flag = (inner if isinstance(inner, tuple) else (inner, {}))
            p.add_argument(*flag[:-1], **flag[-1])
        p.set_defaults(func=fn)
        return p

    v("init", cmd_init, "create the state database, seed notables, show what "
      "to do next",
      (("--no-seed", {"dest": "seed", "action": "store_false"}),),
      (("--preset", {"help": "activate this persona preset now"}),))
    v("doctor", cmd_doctor, "check every precondition (config, bindings, "
      "capabilities, selectors, secrets, scope, consent), then print what to "
      "do next in order",
      (("--online", {"action": "store_true", "help": "also start Chromium "
                                                     "and probe the session "
                                                     "(+ block banner)"}),),
      (("--verbose", "-v", {"dest": "verbose", "action": "store_true",
                             "help": "also print the notes (things that are "
                                     "fine as they are, but worth "
                                     "knowing)"}),))
    v("mode", cmd_mode, "show or choose the Facebook account mode: A (separate "
      "read profile, scraper owns the browser) or C (one browser, core owns "
      "it and the reader shares it)",
      (("mode", {"nargs": "?", "help": "A or C; omit to show the current "
                                       "mode and its resolved profiles"}),))
    v("login", cmd_login, "one-time interactive login into the browser "
      "profile (headed window; you press Enter when done)",
      ("--headless", {"action": "store_true", "help": "attempt without a "
                      "window (works only if already logged in)"}),
      ("--read", {"action": "store_true", "help": "log into the mode A READ "
                  "profile (the scraper's own browser identity), not the "
                  "writer's; refused in mode C"}),
      ("--check", {"action": "store_true", "help": "answer whether that "
                   "profile already holds a persistent context; never launches "
                   "a browser and never takes the round lock"}))
    v("x-probe", cmd_x_probe, "measure selector liveness on one URL "
      "(DOM drift is diagnosed by measurement, not by guessing)",
      (("url",),),
      (("--out", {"help": "report path (default state/probe_report.json)"}),))

    sp = sub.add_parser("scope", parents=[common], help="what counts as "
                        "\"your scope\" — the guard that refuses to act "
                        "outside your containers")
    ssub = sp.add_subparsers(dest="action", required=True)

    def nsub(base, name, *a, **kw):
        # the deployment flags (--json/--config/...) are legal after the verb,
        # so every parser level needs the same parents
        return base.add_parser(name, parents=[common], *a, **kw)

    p = nsub(ssub, "add", help="add a group/page/profile container")
    p.add_argument("url")
    p.add_argument("--kind", default="",
                   help="override the kind derived from the url "
                        "(group|page|profile)")
    p.add_argument("--membership", default="joined",
                   help="joined (group) | owned (page)")
    p.add_argument("--risk", default="normal", choices=("normal", "high"))
    p.add_argument("--note", default="")
    nsub(ssub, "list")
    for act in ("on", "off"):
        p = nsub(ssub, act)
        p.add_argument("id", type=int)
    p = nsub(ssub, "risk")
    p.add_argument("id", type=int)
    p.add_argument("level", choices=("normal", "high"))
    p = nsub(ssub, "remove", help="delete a container from scope (refuses "
                                  "while live work references it; history "
                                  "is kept)")
    p.add_argument("id", type=int)
    p = nsub(ssub, "classify", help="say what a container is about: a topic "
                                    "and tags that prompts may use")
    p.add_argument("id", type=int)
    p.add_argument("--topic", default=None,
                   help="what it talks about; '' clears it")
    p.add_argument("--tag", action="append", default=None,
                   help="repeatable; replaces the whole tag set")
    p.add_argument("--confidence", type=float, default=None)
    p = nsub(ssub, "discover", help="read the account's own containers from "
                                    "the logged-in browser and propose them")
    p.add_argument("--apply", action="store_true",
                   help="add every found container to scope")
    p.add_argument("--headed", action="store_true",
                   help="show the browser window")
    sp.set_defaults(func=cmd_scope)

    pp = sub.add_parser("persona", parents=[common], help="who the tool "
                        "writes as — a person, not a per-send flag")
    psub = pp.add_subparsers(dest="action", required=True)
    nsub(psub, "list")
    p = nsub(psub, "use")
    p.add_argument("id")
    nsub(psub, "show")
    p = nsub(psub, "new", help="write a custom persona from flags (the "
                               "agent does this when the user describes "
                               "a character)")
    p.add_argument("id")
    p.add_argument("--name")
    p.add_argument("--archetype", default="")
    p.add_argument("--goal", default="")
    p.add_argument("--personality")
    p.add_argument("--taboo", action="append", help="a topic you never touch")
    p.add_argument("--sample", action="append",
                   help="a line you would actually write (repeatable)")
    p.add_argument("--voice", action="append", metavar="KEY=VALUE",
                   help="e.g. --voice sentence_len_min=8")
    p.add_argument("--shared", action="store_true",
                   help="write to the machine-wide persona pool, so other "
                        "deployments can use it too (default: this "
                        "deployment's own state folder)")
    p.add_argument("--use", action="store_true", help="activate immediately")
    p = nsub(psub, "style", help="learn the voice profile from your own "
                                 "sent replies + persona sample lines")
    p.add_argument("--limit", type=int, default=40)
    pp.set_defaults(func=cmd_persona)

    gp = sub.add_parser("goal", parents=[common], help="what the persona is "
                        "trying to achieve (a sentence, not a KPI)")
    gsub = gp.add_subparsers(dest="action", required=True)
    p = nsub(gsub, "set")
    p.add_argument("text")
    nsub(gsub, "show")
    gp.set_defaults(func=cmd_goal)

    np = sub.add_parser("notable", parents=[common], help="the safety net: a "
                        "public figure must never get an AI reply")
    nst = np.add_subparsers(dest="action", required=True)
    p = nsub(nst, "check")
    p.add_argument("name")
    p = nsub(nst, "upsert")
    p.add_argument("name")
    p.add_argument("--status", required=True,
                   choices=("notable", "public_person", "watch",
                            "verified_normal"))
    p.add_argument("--evidence", default="",
                   help="how you know — required for a confirmed notable")
    p.add_argument("--category", default="", help="e.g. 政治人物, 演員")
    p.add_argument("--url", default="")
    p.add_argument("--confidence", type=float, default=0.0)
    p = nsub(nst, "list")
    p.add_argument("--stale-d", type=int, dest="stale_d",
                   help="only entries older than N days (research overdue)")
    p.add_argument("--limit", type=int, default=200)
    p = nsub(nst, "seed")
    p.add_argument("--path", help="csv to seed from (default data/"
                                  "notables_seed.csv)")
    p = nsub(nst, "delete")
    p.add_argument("name")
    p = nsub(nst, "merge", help="two display names, one person")
    p.add_argument("from_id", type=int)
    p.add_argument("into_id", type=int)
    p.add_argument("--evidence", default="")
    p = nsub(nst, "export", help="write the table out (csv header matches "
                                 "data/notables_seed.csv, or .jsonl)")
    p.add_argument("path")
    p.add_argument("--status", default="",
                   choices=("", "notable", "public_person", "watch",
                            "verified_normal"))
    p = nsub(nst, "import", help="load a csv/jsonl list you edited elsewhere "
                                 "(never deletes; reports added/updated/"
                                 "refused)")
    p.add_argument("path")
    p = nsub(nst, "suggest", help="authors that keep showing up in what you "
                                  "scraped, ranked, with a quoted line — the "
                                  "tool counts, you decide")
    p.add_argument("--days", type=int, default=30,
                   help="how far back to look (default 30)")
    p.add_argument("--min-hits", dest="min_hits", type=int, default=3)
    p.add_argument("--limit", type=int, default=25)
    p.add_argument("--include-known", dest="include_known", action="store_true",
                   help="also list authors already in the table")
    np.set_defaults(func=cmd_notable)
