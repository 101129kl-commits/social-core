"""`facebook doctor` — every precondition checked before a real account is
bothered, plus the selector-liveness check that replaces the old ritual of
re-probing and hand-editing selectors.toml.

Offline by default (no network, no browser): config, paths, data files,
persona, provider bindings and capabilities, secrets, scope, queue state.
`--online` additionally starts Chromium and asks the browser provider
whether the session actually looks logged in and whether a block banner is
up — the two things that make a "healthy" install send nothing.
"""

from pathlib import Path

import time

from . import account_mode, atoms, briefing, campaign, dialect, packs
from . import providers
from .lock import holder


def run(cfg, st, online=False, pacer=None, readers=None, writers=None):
    checks = []
    problems, warnings, notes = [], [], []

    def check(name, ok, detail="", probs=None, warns=None, notes_ok=None):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        for p in probs or []:
            problems.append(f"{name}: {p}")
        for w in warns or []:
            warnings.append(f"{name}: {w}")
        for n in notes_ok or []:
            notes.append(f"{name}: {n}")

    # ---- config -----------------------------------------------------------
    exists = Path(cfg.paths.config).exists()
    check("config file", exists, str(cfg.paths.config),
          [] if exists else [f"no config at {cfg.paths.config}: the repo ships "
                             f"config/config.toml (or point --config / "
                             f"$SOC_HOME at yours)"])
    cp = cfg.problems()
    check("config keys", not cp, "; ".join(cp), cp)

    # ---- the platform pack (M0.2 ③) ---------------------------------------
    # Which platform this deployment talks to is now a declared fact with a
    # manifest the registry can load, instead of a shape the engine guesses from
    # a URL. Two quiet failures are worth stopping before a real account is
    # bothered: the id names a pack that cannot load at all, and the id was
    # changed underneath a scope table whose keys were written in another pack's
    # grammar (nothing errors — every container simply stops matching).
    pd = packs.describe(cfg)
    check("platform pack", pd["ok"],
          f"{pd['id']} — {pd.get('display_name') or 'no display name'} "
          f"(selected by {pd['source']}, loaded as "
          f"{pd.get('origin') or 'built-in table'}; keys look like "
          f"{', '.join(pd['container_prefixes']) or '(opaque, none declared)'}; "
          f"{pd['container_law'] or 'no container samples'})"
          + (f"; could switch to: "
             f"{', '.join(p for p in pd['known'] if p != pd['id'])}"
             if len(pd.get("known") or ()) > 1 else "")
          # ⑥: the dials the platform owns, named here so a reader can see that a
          # pack contributed settings at all. A fact that only `config show` can
          # say is a fact an operator has to already know to go and ask for.
          + ("; ships no knobs of its own" if not pd["knobs"] else
             f"; owns {len(pd['knobs'])} dial(s) "
             f"[{', '.join(pd['knob_sections'])}] "
             + ", ".join(pd["knobs"])),
          [] if pd["ok"] else [pd.get("problem") or
                               "this deployment selects a pack that cannot be "
                               "loaded"])
    if pd["ok"]:
        try:
            _keys = [str(r["key"] or "") for r in
                     st.containers(enabled_only=False)]
        except Exception:                 # a fresh db has no rows yet
            _keys = []
        if _keys:
            _pk = packs.resolve(pd["id"])
            dead = [k for k in _keys
                    if not _pk.classify_container(k).get("addressable")]
            if len(dead) == len(_keys):
                warnings.append(
                    f"[platform] id = {pd['id']}, but none of your "
                    f"{len(_keys)} scope container(s) is somewhere this "
                    f"platform can scope ({', '.join(sorted(dead)[:3])}"
                    f"{'...' if len(dead) > 3 else ''}). Those keys were "
                    f"written in another pack's grammar and switching "
                    f"`[platform] id` does not translate them, so every one of "
                    f"them has quietly stopped matching a target: go back with "
                    f"`%PROG% config set platform.id <the old one>`, or run this "
                    f"platform in its own state directory (M0.3) instead of "
                    f"reusing this one")
            elif dead:
                warnings.append(
                    f"{len(dead)} of {len(_keys)} scope container(s) are "
                    f"somewhere {pd['id']} cannot scope "
                    f"({', '.join(sorted(dead)[:3])}"
                    f"{'...' if len(dead) > 3 else ''}): they can never match a "
                    f"target, so they look like permission and behave like "
                    f"nothing. Re-add them in this platform's vocabulary")

    # ---- the voice an answer is spoken in (M0.2 ⑤) -------------------------
    # An automated caller branches on a number, and two platforms' contracts
    # disagree about which number means what. So the accent in force is a fact
    # doctor states, with who chose it: an operator who set `[platform] id` and
    # never wrote an `[output]` line needs to know the accent changed with it,
    # and an operator who typed a voice nobody defined needs to know which voice
    # actually answered rather than believing their own typo was in force. Two
    # things are warned about rather than failed: a refused value (the config
    # problem behind it is already reported by `config keys`, and failing both
    # would read like two faults where there is one), and a platform whose pack
    # never declared an accent at all — that is a pack that has a contract for
    # exit codes and payload shape and has not said so, which is how M1's PTT
    # pack could end up answering in facebook's numbers while both sides believe they
    # are speaking their own.
    od = dialect.describe(cfg)
    owarn = []
    if od["refused"]:
        owarn.append(od["refused"] + " (the config problem itself is under "
                                   "`config keys`)")
    if not od["pack_voice"] and od["chosen_by"] == "built-in default":
        owarn.append(
            "nobody declared an accent for this platform, so facebook's is being "
            "used as the built-in default. A pack that has its own contract for "
            "exit codes and payload shape has to say so in its manifest "
            "(`voice = \"ptt\"`), or its callers read facebook's rc table while "
            "believing they got their own — and a caller that branches on rc 3 "
            "or rc 4 will do the wrong thing here all day, quietly")
    check("output voice", od["voice"] in dialect.known(),
          f"in force: {od['voice']} — {od['meaning']}; chosen by "
          f"{od['chosen_by']}; the pack declares "
          f"{od['pack_voice'] or 'no voice of its own'}; the mapping is one "
          f"table with {len(dialect.TABLE)} core answers "
          f"(docs/PROTOCOL.md §3); knob output.dialect, env {od['env']}, flag "
          f"--dialect; other voices: {', '.join(od['alt_voices'])}",
          warns=owarn)

    # ---- the gate's atoms (M0.2 ④) ----------------------------------------
    # Who is allowed to say "no", and how final that no is, stopped being an
    # if-chain inside the gate and became a registry with owners. Two facts a
    # config diff cannot show are worth stopping a deployment over. One: which
    # checks a knob has switched off — a hold that a boolean turned off reads,
    # from `pending`, exactly like a hold that did not match, which is the same
    # class of bug this repo keeps meeting (the cap table, the config-problem
    # lists, the consent snapshot). Two: whether this platform can answer `block`
    # at all. The second is a warning and not a failure, deliberately: facebook spent a
    # year on core holds plus its own rules and is not broken, it simply has no
    # third answer, and will meet the platform's real rules one thrown-away
    # attempt at a time against a live account instead of in a JSON payload. That
    # is the pack author's call — which of its rules are physics and which are the
    # humanizer's problem — but the author has to make it, because an undeclared
    # rule is a rule that only exists in somebody's prose.
    at = atoms.described(cfg)
    bad, atom_warns = atoms.problems(cfg)
    off = [a["id"] for a in at if not a["enabled"]]
    blocks = [a["id"] for a in at if a["tier"] == "block"]
    pack_owned = [a for a in at if a["owner"].startswith("pack:")]
    lim = atoms.limits_report()
    lim_txt = ", ".join(("%s=%s bytes in %s" % (k, v["max_bytes"], v["encoding"])
                         if v.get("max_bytes") else
                         "%s=%s characters" % (k, v.get("max_chars")))
                        for k, v in lim.items()) or "none declared"
    # The warning is about `block`, not about atoms in general: facebook's
    # `ai_tell` is a pack hold, and a deployment that owns a hold still has
    # no third answer — suppressing the warning because *some* pack atom
    # exists would say the opposite of what `status` reports.
    pack_blocks = [a for a in pack_owned if a["tier"] == "block"]
    no_atoms_warn = [] if (pack_blocks or not pd["ok"]) else [
        f"pack {pd['id']} declares no block-tier gate atom (text_limits() "
        f"or a tier='block' gate_atoms() entry), so "
        f"nothing in this deployment can ever answer 'block': a draft the site "
        f"would refuse at submit time burns a send attempt and marks the account "
        f"instead of being stopped up front. Which of this platform's rules are "
        f"physics and which are the humanizer's problem is the pack author's "
        f"call, but it has to be made: an undeclared rule only exists in "
        f"somebody's prose, and prose is how a byte limit ends up being "
        f"self-reported as '大致符合'"]
    check("gate atoms", not bad,
          "tiers: tier / hold / block; %d atom(s): %d core, %d from pack %s; "
          "%d can answer block (%s); platform text limits: %s; %s" % (
              len(at), len(at) - len(pack_owned), len(pack_owned),
              packs.active_id(), len(blocks), ", ".join(blocks) or "none",
              lim_txt,
              (f"{len(off)} core hold(s) switched off by a knob: "
               f"{', '.join(off)}") if off else "no core hold is switched off"),
          probs=bad, warns=atom_warns + no_atoms_warn)
    for purpose in ("feed", "comments", "replies", "profile"):
        name = cfg.read_provider(purpose)
        if not name:
            problems.append(f"[read].{purpose} is not bound to a provider")
    for kind in providers.base.KINDS_WRITE:
        if not cfg.write_provider(kind):
            warnings.append(f"[write] has no binding for {kind!r}")

    # ---- paths / state ----------------------------------------------------
    try:
        cfg.paths.ensure()
        writable = True
        probe_path = cfg.paths.state / ".write_test"
        probe_path.write_text("x", encoding="utf-8")
        probe_path.unlink()
    except OSError as e:
        writable = False
    check("state writable", writable, str(cfg.paths.state))
    pid, role = holder(cfg.paths.lock)
    check("no round is running", not pid,
          "" if not pid else f"pid {pid} ({role}) holds {cfg.paths.lock}",
          warns=[] if not pid else [f"a {role} round is running; concurrent "
                                    f"rounds double the tempo"])

    # ---- data files --------------------------------------------------------
    words = cfg.read_words()
    check("sensitive words", bool(words),
          f"{len(words)} words from {cfg.paths.words}",
          [] if words else [f"{cfg.paths.words} is missing or empty — the "
                            f"gate has no sensitive-word rule"])
    check("notables seed", cfg.paths.seed_csv.exists(), str(cfg.paths.seed_csv))
    from . import persona
    presets = persona.list_presets(cfg)
    broken = [p["id"] for p in presets if p["name"] == "(unreadable)"]
    sources = {s: sum(1 for p in presets if p["source"] == s)
               for s in ("repo", "shared", "custom")}
    check("presets", bool(presets),
          f"{len(presets)} personas available (repo {sources['repo']}, "
          f"shared {sources['shared']}, local {sources['custom']})",
          [f"preset {b} cannot be parsed" for b in broken])
    pid, pdata, pproblems = persona.active_persona(cfg, st)
    check("active persona", bool(pdata),
          (f"{pid}: {persona.brief(pdata)}" if pdata else "none set — "
           "`%PROG% persona use <preset>`"), pproblems,
          [] if pdata else ["no active persona: generation cannot start"])

    # ---- what the platform pack asks the doctor to check -------------------
    # The pack's own questions, run through `packs.doctor_checks`. This block
    # used to import one platform's provider module and print its row for every
    # deployment on any platform; the row is declared now, so a PTT deployment
    # stops being told its Facebook selectors are fine and a Facebook deployment
    # keeps the row it always had. The core does not decide whether a missing
    # selector is a warning or a note - the pack that shipped the defaults does -
    # and a pack that declares the hook badly gets one red row rather than a
    # traceback, because an operator is already here to find out what is wrong.
    for row in packs.doctor_checks(cfg):
        check(row["name"], row["ok"], row["detail"], row["problems"],
              row["warnings"], row["notes"])

    # ---- the scheduled background ------------------------------------------
    # Core, not a pack: every platform's drafts read the same collected
    # background. Off is honest and green; enabled-but-empty is red only once
    # something was actually attempted, because a fresh deployment has not had
    # its first round yet and calling that a fault teaches people to ignore red.
    try:
        row = briefing.doctor_row(cfg, st)
        check(row["name"], row["ok"], row["detail"], row["problems"],
              row["warnings"], row["notes"])
    except Exception as e:
        check("briefing", False, f"cannot read: {e}", [str(e)])

    # ---- the shared campaign layer (M7.1) -----------------------------------
    # Same four states as briefing: off is honest and green, a declared
    # campaign whose definition is missing or broken is red, and a campaign
    # that is declared but has not entered a phase is a warning.
    try:
        row = campaign.doctor_row(cfg, st)
        check(row["name"], row["ok"], row["detail"], row["problems"],
              row["warnings"], row["notes"])
    except Exception as e:
        check("campaign", False, f"cannot read: {e}", [str(e)])

    # ---- campaign red lines and declared volumes (M7.4) --------------------
    # Two more columns beside the campaign row. One: which red-line words
    # also sit in data/sensitive_words.txt — a draft with one of them is
    # held twice, and an operator who did not know that reads a double
    # reason as a bug. Two: the declared target volumes against the
    # machine's shared soft cap — a preview, not enforcement (each
    # deployment's own [limits] stays the cap, law 5).
    try:
        row = campaign.redline_doctor_row(cfg)
        check(row["name"], row["ok"], row["detail"], row["problems"],
              row["warnings"], row["notes"])
    except Exception as e:
        check("campaign redlines", False, f"cannot read: {e}", [str(e)])
    try:
        row = campaign.volume_doctor_row(cfg)
        check(row["name"], row["ok"], row["detail"], row["problems"],
              row["warnings"], row["notes"])
    except Exception as e:
        check("campaign volume", False, f"cannot read: {e}", [str(e)])

    # ---- provider bindings + capabilities ---------------------------------
    readers = readers or None
    if readers is None:
        from .readers import Readers
        try:
            readers = Readers(cfg, st)
        except Exception as e:
            check("read providers", False, f"cannot build: {e}", [str(e)])
    if readers:
        health = {}
        try:
            health = readers.health(online=bool(online))
        except Exception as e:
            problems.append(f"read providers: health failed: {e}")
        for name, h in health.items():
            check(f"read:{name}", h.get("ok"),
                  f"purposes {h.get('purposes')}", h.get("problems"))
    from .writers import Writers
    from .shared.queue.store import Store
    store = pacer.store if pacer else Store(str(st.path))
    writers = writers or Writers(cfg, st, store)
    wh = {}
    try:
        wh = writers.health(online=bool(online))
    except Exception as e:
        problems.append(f"write providers: health failed: {e}")
    for name, h in wh.items():
        check(f"write:{name}", h.get("ok"),
              f"kinds {h.get('kinds')}", h.get("problems"),
              h.get("warnings"))
    for name in sorted(set(list(wh) + (list(health) if readers else []))):
        missing = cfg.missing_secrets(name)
        if missing:
            check(f"secrets:{name}", False,
                  f"env vars not set: {missing}",
                  [f"secret(s) {missing} not set for provider {name}"])

    # ---- account mode (A | C) ----------------------------------------------
    # The one row the merge adds: which browser identity the read side may
    # touch. A deployment that asked for C must not silently become a second
    # identity, so the row states the mode, who owns the browser, and the
    # profile paths the decision resolved to.
    #
    # Only the pack that has the choice is asked about it: A/C describes the
    # Facebook scraper (a separate read profile or a shared browser), and a
    # Threads/PTT deployment has no such fork. Asking anyway would print a
    # true sentence about a machine that is not standing on that platform.
    hook = getattr(packs.active(), "account_modes", None)
    modes = tuple(hook()) if callable(hook) else ()
    plan = dict(getattr(cfg, "account_plan", None) or {})
    if plan and modes:
        read_p = Path(plan.get("read_profile") or "")
        write_p = Path(plan.get("write_profile") or "")
        mode_notes = []
        if account_mode.is_split(plan.get("mode")):
            # One owner for the profile question, so this row, `login --check`
            # and the reader's `health().profile_ok` cannot disagree about one
            # profile. It used to be `read_p.exists()`, which called a profile
            # "there" the moment somebody made a directory, and stayed silent
            # when all it held was a copied state file — the exact thing Task
            # A1 exists to refuse. `read_profile_state()` says which of those
            # the filesystem shows, and the note repeats that answer rather than
            # inventing a third one.
            read_st = account_mode.read_profile_state(plan)
            if not read_st["logged_in"]:
                mode_notes.append(
                    f"read profile {read_st['profile']} is not a logged-in "
                    f"persistent context: {read_st['why']}; one-time human "
                    f"login needed (`@PROG@ login --read`)")
            if read_p == write_p:
                problems.append("mode A resolved read == write")
        check("account mode", plan.get("mode") in account_mode.MODES,
              f"{plan.get('mode')} ({plan.get('source')}): "
              f"{plan.get('browser_owner')} owns the browser"
              + ("; shared session" if plan.get("shared_browser") else ""),
              [], [], mode_notes)

    # ---- scope -------------------------------------------------------------
    scope = st.containers(enabled_only=False)
    enabled = [c for c in scope if c["enabled"]]
    check("scope", bool(enabled), f"{len(scope)} container(s), {len(enabled)} "
                                  f"enabled",
          [] if enabled else ["no enabled container: nothing will be "
                              "patrolled (`%PROG% scope add <url>`)", ],
          [] if scope else ["scope empty — the send guard is off until you "
                            "add a container"])

    # ---- queue / pacing ----------------------------------------------------
    from .pacer import Pacer
    pacer = pacer or Pacer(cfg, st, writers, store=store)
    snap = pacer.snapshot()
    check("pause state", True, snap["pause_reason"] or "not paused", [],
          [f"paused: {snap['pause_reason']}"] if snap["paused"] else [])
    check("daily cap", snap["budget_left_today"] > 0,
          f"{snap['budget_left_today']} of {snap['daily_comment_cap']} left "
          f"today", [],
          [] if snap["budget_left_today"] else ["daily cap already spent"])
    check("read budget", (readers.budget_left() if readers else 1) > 0,
          f"{readers.budget_left() if readers else '?'} fetches left today",
          [], [])
    check("active window", True,
          f"{cfg.limits.active_hours} ({cfg.tz})"
          + (" + weekend rest" if cfg.limits.weekend_rest else ""),
          [], [] if pacer.window.allowed(time.time())
          else ["outside the active window now; sends are postponed, not "
                "lost"])
    check("queue", True, f"actions: {snap['queue'] or 'empty'}", [],
          [f"{snap['queue'].get('needs_human', 0)} action(s) at needs_human"]
          if snap["queue"].get("needs_human") else [])

    # ---- notifier ----------------------------------------------------------
    from . import notify
    notifier = notify.build(cfg, st)
    check("notifier", True, getattr(notifier, "channel", "?"),
          notifier.check(), notify.problems(cfg, st, notifier))

    # ---- the machine, not this deployment ------------------------------------
    # These are the only two checks whose subject can be broken by a NEIGHBOUR:
    # neither lives under `state/<platform>/`, and both are shared by every
    # deployment on this box. The thresholds are not invented here — `describe`
    # and `soft_state` already decide what counts as absent, unreadable, over or
    # unknown, and `soc ledger` / `soc status-all` report those same answers. What
    # doctor adds is the one line a person can act on, before the first round
    # rather than after a week of sends nobody noticed.
    from . import ledger
    rec = ledger.describe(cfg)
    if rec["unreadable"]:
        # A problem, not a warning: until a person moves or rebuilds the file,
        # nothing on this machine can answer "what is this box's shared day
        # total", and waiting does not fix a file that is not a database.
        check("shared ledger", False,
              f"{rec['path']} — it is there, but it will not open",
              ["the shared record could not be opened, so this machine cannot "
               "see its own deployments: move the file aside (it rebuilds itself "
               "on the next verb) or restore it; waiting changes nothing. The "
               "verbs that read it answer `deployment_broken` for the same "
               "reason"], [])
    elif not rec["present"]:
        check("shared ledger", True,
              f"{rec['path']} — not there yet: no verb has run on this machine "
              "with this record, and the first one that runs creates it", [], [],
              ["nothing registered yet; until then, `soc status-all` and "
               "`soc ledger` can only speak for this deployment"])
    else:
        gone = rec["stale_count"]
        check("shared ledger", True,
              f"{rec['path']} — {len(rec['rows'])} deployment(s) registered, "
              f"{len(rec['consents'])} agreement row(s), last use "
              f"{'unknown' if not rec['rows'] else ''}".rstrip(),
              [], [],
              [f"{gone} registered row(s) point at a folder or database that is "
               "no longer on disk; the record keeps them as staleness instead of "
               "deleting them, which is what it was designed to do"]
              if gone else [])

    soft = ledger.soft_state(cfg)
    if soft["cap_problem"]:
        # A typo in an environment variable is worth a red line, because its
        # effect is silent in exactly the wrong direction: the machine cannot tell
        # "under the cap" from "unknown", so every send nobody approved is parked
        # and the operator sees a queue that will not drain.
        check("shared soft cap", False, f"$SOC_SOFT_CAP: {soft['cap_problem']}",
              [f"$SOC_SOFT_CAP cannot be read as a whole number, so the shared "
               "day total cannot be judged: until it is fixed, what the machine "
               "can see is a floor rather than the total, and unapproved sends "
               "are parked on purpose"], [])
    elif soft["answer"] == "off":
        check("shared soft cap", True,
              "no shared cap set ($SOC_SOFT_CAP unset): each deployment's own "
              "caps are the only limits, and that is the shipped behaviour",
              [], [])
    else:
        n = len(soft["deployments"])
        detail = (f"{soft['total']} of {soft['cap']} send(s) across {n} "
                  f"deployment(s) on this machine")
        over = soft["over"]
        check("shared soft cap", True,
              detail + (" — over the shared total: a send nobody has approved is "
                        "held for a person, an approved one may still go under "
                        "its own platform's cap" if over else
                        " — under the shared total, sends go on their own tempo"),
              [],
              [f"the shared day total cannot be established (a registered "
               "deployment's spend or the shared record itself is unreadable), so "
               f"{soft['total']} is a floor, not the total — see the `shared "
               "ledger` check above"] if soft["answer"] == "unknown" else [],
              [f"new AI-initiated sends now need a person; `soc status-all` names "
               f"whose day this is, and `ok <draft>` approves a parked one"]
              if over else [])

    for text in cfg.warnings():
        # a provider option key the provider does not read is worth saying out
        # loud, but a fork may have added it, so it is a warning and not a red
        warnings.append(f"config: {text}")

    # ---- consent: the switch that decides whether anything will be sent ---
    # It is a FAILURE, not a warning, because a deployment that never sends is
    # not doing its job — and the only way an operator finds that out is if the
    # tool says so before the first round instead of after a week of nothing.
    from . import consent as consent_mod
    cs = consent_mod.state_of(cfg, st)
    hint = f" — `{cs['command']}`" if cs["command"] else ""
    # What has already happened under these settings, quoted in the same line as
    # the request to agree to them: "nobody has agreed yet, and nothing has gone
    # out" is a different ask from "nobody has agreed yet, and 214 sends have
    # already gone out this month" — the first is a rehearsal decision, the
    # second is ratifying a deployment that is already working, and the operator
    # should not have to run two commands to find out which one they are making.
    said = consent_mod.track_sentence(cfg, st)
    if cs["dry_run"]:
        # one problem line, not two: the track record is the reason the ask is
        # cheap, not a second thing to fix, and a doctor that reports two
        # problems for one action is how a punch list stops being read.
        check("consent", False, f"{cs['why']}{hint} — {said}",
              [f"{cs['why']} — {said}"], [])
    else:
        # A pending difference is only a red light when the policy you agreed to
        # makes it stop sends. With the shipped [consent] recheck_guarded = false
        # it stays a yellow light, because scout discovery legitimately adds and
        # removes containers on its own, and a tool that stopped every time the
        # group list moved would be fighting its own design.
        pending = cs["pending"] and cs["required"] and cs["blocks_sends"]
        soft = []
        if cs["pending"] and cs["required"] and not pending:
            soft.append(f"{len(cs['changed'])} setting(s) changed since you "
                        f"agreed and sends continue anyway — read them with "
                        f"`%PROG% consent show`, then decide ("
                        f"`%PROG% consent grant`, or turn on [consent] "
                        f"recheck_guarded to make changes wait for you)")
        if not cs["required"]:
            soft.append("the ledger is off ([consent] require = false): "
                        "settings can change with nobody agreeing to them")
        check("consent", not pending,
              (f"agreed {cs['agreed_hash']} on {cs['granted_day']} — {said}"
               + (f" | {len(cs['changed'])} change(s) pending" if cs["pending"]
                  else ""))
              if cs["granted"] else "in force (ledger off)",
              [f"settings changed since you agreed; sends are held until you "
               f"accept the difference (`%PROG% consent show`, then `%PROG% consent "
               f"grant`)"] if pending else [], soft)
    # ---- retention: a state directory that only grows --------------------
    from . import upkeep as upkeep_mod
    forced, size = upkeep_mod.over_budget(cfg)
    check("state size", not forced,
          f"{size / 1048576:.1f} MiB of "
          f"{cfg.retention.get('max_db_mb')} MiB allowed "
          f"(raw payload {cfg.retention.get('events_days')}d, logs "
          f"{cfg.retention.get('audit_days')}d; 0 = keep forever)",
          [f"over [retention] max_db_mb: `%PROG% db prune --dry-run` shows what "
           f"would go"] if forced else [],
          [])

    # ---- what a person still has to do, in the order that unblocks them ---
    setup_items = _setup_report(problems)
    ok = not problems
    return {"ok": ok, "online": bool(online), "checks": checks,
            "problems": problems, "warnings": warnings, "notes": notes,
            "setup": setup_items,
            "asks": [item["command"] for item in setup_items],
            "identity": cfg.identity,
            "read_bindings": {p: cfg.read_provider(p) for p in
                              ("feed", "comments", "replies", "profile")},
            "write_bindings": {k: cfg.write_provider(k) for k in
                               providers.base.KINDS_WRITE}}


# The order is not decoration. `login` has to come before anything that reads,
# a persona before anything can be generated, scope before the send guard means
# anything, and consent LAST because consenting to a half-configured deployment
# is how people end up agreeing without reading.
ASK_RULES = (
    ("login", "log in the account this deployment writes as",
     "%PROG% login", ("no browser profile", "run `%PROG% login`",
                       "no logged-in profile")),
    ("persona", "pick who the tool writes as",
     "%PROG% persona use <preset>   (see: %PROG% persona list)",
     ("no active persona", "persona:")),
    ("scope", "add the containers it may act on — until you do, the send "
              "guard is off and it will act anywhere",
     "%PROG% scope add <url>", ("no enabled container", "scope empty",
                             "scope:")),
    ("consent", "read what it would do and agree to it; until then the "
                "deployment rehearses and nothing is %SEND_PAST%",
     "%PROG% consent show   # then %PROG% consent grant",
     ("consent:", "consent ")),
    ("binding", "a purpose is bound to a provider that cannot serve it; either "
                "re-bind it or accept that action kind as unavailable",
     "%PROG% config explain write.post   # or %PROG% config set "
     "%PROG% write.post <provider>",
     ("cannot do",)),
    ("secrets", "a provider needs an environment variable that is not set",
     "set it in .env (see .env.example)", ("secret(", "env vars not set")),
    ("words", "the sensitive-word list is missing, so the gate has no teeth",
     "%PROG% doctor --verbose   # data/sensitive_words.txt ships with "
     "the repo",
     ("sensitive words",)),
)


def _setup_report(problems):
    """Turn a list of red lights into a numbered punch list.

    A fresh deployment used to print 4 FAIL and 7 WARN with no order, which
    left the operator (or the agent) to guess which of them blocked real work.
    Each item here carries the command that clears it, and the list is in the
    order that actually unblocks the next one.
    """
    out = []
    for name, why, command, needles in ASK_RULES:
        hits = [p for p in problems
                if any(n in p.lower() for n in needles)]
        if not hits:
            continue
        # The action is the platform's word: a PTT deployment pushes, it does
        # not click. Filled here, where the pack is bound, rather than in the
        # module-level table (which loads before any config does).
        out.append({"id": name,
                    "why": why.replace("%SEND_PAST%",
                                       packs.nouns()["send_past"]),
                    "command": command, "evidence": hits[:3]})
    return out
