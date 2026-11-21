# Live checklist: the machine, the browser, the account

The offline suite proves the tool's logic. It cannot prove that *this* Chromium
profile can read *this* group, or that Facebook's checkpoint string still
matches what the shipped selectors expect. Those need the deployment machine,
and this is the order to do them in.

Two people are involved. The agent runs the numbered checks and reports what
came back. A human does three things only: type the password in the browser
window, decide the scope, and give consent. Everything below is safe to run in
order — nothing in steps 1-9 sends anything, because sending requires a consent
record and there isn't one yet.

## 0. Before anything else

The first command is free and offline; run it before installing anything,
because it tells you what is missing on a blank folder:

```bash
python -m fb2 doctor --json      # works with no install, no venv, no network
```

Python 3.11+ is the only requirement to run that. `fb2` (the console script)
exists after `pip install -e .`; until then use `python -m fb2`.

- [ ] `python -m fb2 --version` prints `fb2 2.0.0` and rc is 0.
- [ ] doctor is red here **on purpose** — it lists what setup is left. Read the
      numbered `NEXT` list; it is ordered so each step unblocks the next.

## 1. Install

```bash
python -m venv .venv && .venv/Scripts/activate      # Windows
pip install -e .
playwright install chromium                          # ~100 MB, one time
```

- [ ] `python -m fb2 doctor` no longer complains about a missing browser module.

A fresh profile with no browser is the single most common reason a "working"
deployment reports `read:browser` red — check this before blaming the login.

## 2. Init and settings

```bash
fb2 init
fb2 config show            # what is set, and which file set it
fb2 doctor                 # the punch list again, shorter now
```

- [ ] init prints the ordered setup and mentions that consent is step six.
- [ ] `config show` counts settings by who wrote them (`a verb`, `config.toml`,
      built-in default) — a value nobody chose should read as `built-in default`.

Machine-local things to decide here, not later: `[tz]` (the send window, the
daily caps and the digest hour all follow it, not the host clock) and
`identity` (which account this deployment writes as).

## 3. Login (a human)

```bash
fb2 login                  # opens one headed window; you log in, press Enter
```

- [ ] the profile lands **under this deployment's `state/`**:
      `state/profiles/<identity>/` — a profile written somewhere else means a
      second copy of the login, and the tool will keep reporting "no
      logged-in profile".
- [ ] `fb2 doctor` no longer reports `read:browser` / `write:browser` as
      missing a profile.

While the window is open, look at the page: if Facebook shows a checkpoint,
a "unusual activity" banner or a phone/confirmation prompt, deal with it
**in that window**, and note the exact wording — step 7 compares it against
`docs/checkpoint_decoder.md`.

## 4. Scope and persona (a human decides scope)

```bash
fb2 scope add https://www.facebook.com/groups/<gid>/     # a container you joined
fb2 persona use gentle_auntie
fb2 goal set "one sentence about what the persona is doing here"
fb2 scope list                # risk flags and enabled state, in one screen
```

The one-call version, for whoever collected the answers — `fb2 onboard --url
... --persona ... --goal "..." --set limits.daily_comment_cap=20 --consent
"what you read"`: idempotent, prints what it skipped and what it changed, and
still will not go live by itself (`--live` does that, and without a consent
record the deployment rehearses regardless).

- [ ] `fb2 scope list` shows exactly the containers you mean, nothing else.
      Until a container is added the send guard is **off**: an empty scope means
      the tool may act wherever it lands. This is the question to ask the user,
      not to guess.
- [ ] `fb2 status --json` shows a persona, and `goal` is non-empty.

## 5. One read round, nothing clicked

```bash
fb2 step --json          # no consent yet: this is a rehearsal by construction
fb2 trace e<newest-id>
fb2 find "a phrase you saw" --json
```

- [ ] step rc is 0 (or 2, which means a human is needed — the reason is in the
      payload, not in a stack trace), and the output contains a `DRY RUN` line.
- [ ] if a read fails, the message names the provider and what to run next
      (`run fb2 login`), and risk lists it. A failed read must not look like an
      empty group.
- [ ] `fb2 find` returns the event you just saw. If it announces a filter it
      could not apply, read the note: it means a source has no such column, and
      the tool is telling you instead of quietly ignoring the condition.

Exit codes, because an agent branches on them: `0` fine, `1` config/precondition
or another round holds the lock, `2` a human must look, `5` today's read budget
is spent (reads stop, sends are unaffected).

## 6. Selector drift, measured not guessed

```bash
fb2 x-probe <a-group-url-or-permalink>     # what the shipped selectors actually find
```

- [ ] it prints where the browser ended up (`page after: ...`) and a hit count
      for every shipped selector, naming the ones that matched zero.
- [ ] if it finds nothing but you can see articles on screen, the DOM moved.
      Then create `config/selectors.toml` — it is not shipped, because the
      defaults live in code (`fb2/providers/browser/selectors_default.py`) and
      the file exists only to override. It may override keys that exist, and
      `fb2 doctor` reports any key the provider does not recognise, which is how
      a typo in an override becomes a red light instead of a silent nothing.

Do not "fix" this by loosening a selector until the count is non-zero: a root
that matches ads, comment-input boxes or the sidebar sends the model text that
was never in the thread. Compare counts against what you can count by eye.

## 7. What Facebook actually says today

Open, in the same logged-in profile, a URL you know is in scope, and read the
page the way the tool reads it:

- [ ] the checkpoint / block / login strings the tool expects are listed in
      `docs/checkpoint_decoder.md`. If the live wording differs, fix the
      detection **in code** (the browser provider's `guard_page` strings) and
      note it here — a wall the tool mistakes for a page is a wall that gets
      clicked through.
- [ ] a checkpoint parks the identity as `blocked` (roughly a day) rather than
      failing one action; `fb2 status --json` shows `cooldown_until` **and the
      reason text**. If cooldown ever arrives without a reason, that is a bug:
      the operator should be told what happened, not just "lower the caps".

A manual fingerprint look (offline tests cannot prove this): with the same
profile, load a fingerprint test page and check that the user agent,
`navigator.webdriver`, plugin list, viewport, timezone and locale hang
together. The launch config already drops the automation flag and pins one
locale/timezone; what this look is for is the combination, not any one field.

## 8. Rehearse for real, then decide

```bash
fb2 consent show           # what it would do, what has already happened, in numbers
fb2 status --json          # dry_run: true, and dry_run_reasons says why
```

The rehearsal is the default until someone grants: patrol, gate, drafts, queue
and pacing all run, the queue drains, and every action records
`no-send(dry run):<provider>:<kind>` — the same marker `--no-send` has always
written. Nothing on Facebook changes.

Over a few days, watch:

```bash
fb2 status --json          # gaps, budget left, cooldown, provider health, consent
fb2 risk --json            # data only; acting stays your call
fb2 log --stream audit --since 24h
fb2 db tables              # what the history costs; prune decision lives here
```

- [ ] the rounds are still happening: in `fb2 status`, no container's
      `next_patrol_at` sits far in the past, and the queue counts move between
      two checks. Nothing alerts anyone when the rounds stop, so this line is
      the alarm — with `fb2 step` on a schedule the usual cause is the schedule
      itself, and with `fb2 watch` it is that process having exited.
- [ ] `pacer.gap_audit_cv` is **above 0.5** once a handful of sends exist. In
      rehearsal there is nothing to measure (the queue drains at the pace, but no
      send interval exists until consent is given), so expect `null` early and a
      genuinely uneven spread later; `fb2 status` also prints `in_active_hours`
      and the reason for any cooldown.
- [ ] the read budget is respected: `read_budget_left` falls and rc 5 appears
      when it runs out, without the sends being affected.
- [ ] `db.exact` is false in `status` on purpose: the retention census runs in
      `fb2 db tables`, where the prune decision is made, not in every status
      call an agent makes between actions.

## 9. Agree, and go live (a human)

```bash
fb2 consent show                       # read the printed settings, then
fb2 consent grant --note "caps read; groups A and B only"
fb2 step --json                        # now sends happen
```

`fb2 consent grant` is one person agreeing to a printed list. There is no model
and no session behind it. A later change to a guarded setting — the caps, the
gaps, the active window, weekend rest, the bindings, the scope, the persona, the
goal, `no_send`, the consent policy — puts the sends back on hold and shows the
difference as `limits.daily_comment_cap: 40 -> 400`, or for a scope change
`what changed: added groups/777888999`. The digest hour and the notification
batch never hold a send; if they did, the ledger would get waved through and
stop meaning anything.

- [ ] after granting, `fb2 consent show` prints a track record line ("so far:
      4 send(s) gone out, 2026-11-14 to 2026-11-15; 4 rehearsed without
      clicking; 1 draft(s) held") and the send count matches what
      `fb2 db sql "select count(*) c from actions where status='done' and result
      not like 'no-send%'"` returns. A rehearsal also ends as a finished action
      — that is how a dry run drains its queue — so the marker in the result is
      the only thing separating "clicked" from "would have clicked", in the
      screen, in this query, and in the docs.
- [ ] `fb2 trace e<id>` for a real send shows event -> order -> draft -> action
      -> send time, and the outgoing text is not a near-copy of another one.

## 10. First 48 hours of real sends

```bash
fb2 status --json                # after each batch, not every five minutes
fb2 risk --json
fb2 log --stream audit --since 6h --grep done
fb2 pending && fb2 ack --all     # holds and notifications are rows, not channels
```

Watch for exactly three things, because those are the failure modes that cost
real days: a **cooldown** (why is in the finding), an **unverified send**
(the tool stops and asks instead of retrying blind — `needs_human`, and
`retry` audit events stay at zero), and **out-of-scope refusal** (a send the
guard stopped with rc 2 before clicking).

If the pace is wrong, change the settings that cause it and let consent ask you
again — `fb2 config explain limits.median_gap_s` first, so you know which module
reads the knob and which layer currently sets its value.

## 11. Record what you found

Fill this in and commit the file with it, so the next deployment does not
re-derive everything:

```text
date:                    machine:                 fb2:
python / playwright:     chromium build:
login profile path:      account identity:
scope (containers):      consent note:            granted day:
doctor:            PASS / FAIL   problems:        first failing check:
x-probe roots seen:      live checkpoint wording: differs? yes / no
gap_audit_cv after 48h:  read budget hit?         rc 2 events:
cooldowns seen (reason): unverified sends:       out-of-scope refusals:
db size after 48h:       what I would change:
```

## What this checklist cannot prove

- A live Facebook interaction needs a real machine: `login` and `x-probe` are
  the only verbs with no offline scenario, because both need a Chromium profile
  and a session. Everything else in the suite runs against the `fake` provider.
- Whether the *model's* replies are good ones is not a property of this tool:
  fb2 never calls a model. It hands the outside agent a rendered prompt and
  records what came back; `fb2 trace` is the audit of that.
- Fingerprint quality and checkpoint wording drift are live-only observations.
  They belong in the box above, dated, rather than in a claim.
