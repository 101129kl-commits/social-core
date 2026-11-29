# Deploying fb2

The repo locates itself: there are no absolute paths in code or config, and
nothing writes outside `state/`. Copy it anywhere and it works the same — that
is the property the old deployment kept losing.

## On the machine that will run it

```bash
cd fb-tools-2
python -m venv .venv
.venv/bin/pip install -e .                 # Windows: .venv\Scripts\pip install -e .
.venv/bin/python -m playwright install chromium
.venv/bin/fb2 init                         # creates state/fb2.db, seeds notables
.venv/bin/fb2 doctor                       # offline: bindings, capabilities, secrets, selectors
```

Then, once, by hand:

```bash
fb2 scope add https://www.facebook.com/groups/<gid>/    # a container you joined
fb2 persona use gentle_auntie && fb2 goal set "被動回應親切的阿姨"
fb2 login          # only if a [read]/[write] binding says "browser" —
                   # a pack without a browser has no such verb and says so,
                   # it does not open someone else's site for you
fb2 consent show   # the settings it would send under, printed to be read
fb2 consent grant  # until a person agrees, nothing is ever clicked
fb2 step --json    # the first real round
```

Those four setup steps in one call, for whoever collected the answers:

```bash
fb2 onboard --url https://www.facebook.com/groups/<gid>/ --persona gentle_auntie   --goal "被動回應親切的阿姨" --set limits.daily_comment_cap=20   --consent "I read the caps and the container list" --live
```

`onboard` is idempotent — run it twice and the second run says what it skipped
— it prints what it changed and what is still waiting, and it does not turn
sending on by itself: `--live` does that, and without an agreement on record
the deployment keeps rehearsing regardless. Until `consent grant` there is a
`DRY RUN` line in `fb2 step`, `dry_run` in `fb2 status`, and a red `consent`
line in `fb2 doctor`: the queue still drains, each action is recorded as
`no-send(dry run):<provider>:<kind>`, and nothing on Facebook changes. Rehearsal
mode used to be a flag somebody had to remember for the first week; it is now
the state a person has to consciously leave.

A browser deployment that has just been cloned reports these — they are the
checklist, not a malfunction: `active persona` (pick one), `scope` (add a
container), `read:browser` / `write:browser: no logged-in profile ... run fb2
login`, `consent` (nobody has agreed to the settings yet), and
`write:browser: cannot do page_post`, which is the browser provider stating
that it has no Page-post action at all. That last one is permanent on a
browser-only deployment and is the correct behaviour: fb2 will refuse a Page
post with rc 2 instead of pretending. `fb2 doctor` prints the same findings as
a numbered punch list, in the order that unblocks the next one, each item
carrying the command that clears it — that is what an agent hands the user,
rather than a list of eleven warnings to interpret.

Run `fb2 doctor` again after any change to config, bindings or selectors — it
is the drift check, not a first-run ceremony. Settings changed by a verb
(`fb2 config set`, `fb2 onboard`) that touch a guarded knob put the sends back
on hold until `fb2 consent show` has been read and `fb2 consent grant` has been
run again; `fb2 config explain <key>` says up front whether the key you are
about to change is one of those.

## Windows notes

Set `PYTHONIOENCODING=utf-8` (see `.env.example`) or the Chinese persona text
turns into `□` under a cp1252 console. `state/.lock` records the owning PID and
checks that it is still alive, so a machine that slept mid-round does not leave
a lock that needs deleting. Chromium downloads land in
`%LOCALAPPDATA%\ms-playwright` — a fresh profile with no browser is the single
most common "why is login doing nothing" cause.

## Where the outside model runs

fb2 never calls a model, so nothing in this repo needs an API key. The brain is
whatever agent you already run (Hermes, Claude Code, a script): give it
`skill/SKILL.md`, then it loops:

```
fb2 step --json  →  fb2 answer <id> … --json  →  fb2 ok|no …  →  fb2 ack --all
```

Two options for tempo, and deliberately not a third:

- **cron/systemd/task scheduler** running `fb2 step` every few minutes — the
  pacer keeps the tempo in the queue database, so the schedule can be coarse
  and irregular; nothing needs to stay resident.
- **`fb2 watch`** in a terminal or service — same rounds in a loop, and it holds
  the lock so a stray `step` refuses with rc 1 instead of doubling the pace.
  The wake-up time is computed from the queue and the patrol timers, not from a
  fixed poll; `--cycles N` stops after N rounds and `--cycle-cap S` caps how
  long one wait may be (default 900 s), which is what a harness wants so a
  stopped watch cannot sleep the whole day away.

Do not run both at the same interval: the lock makes that safe, but you will
wonder why the tempo looks like two agents.

Nothing watches the watcher: a round that stops does not alert anyone. You
notice it in `fb2 status` — a container whose `next_patrol_at` is long in the
past, or open jobs that have stopped moving — or the user asks why nothing
arrived. The scheduled option has no resident process to die; `watch` does, so
if you use `watch`, put it under something that restarts it, and keep the
schedule coarse enough that a missed round is only a later round.

## Two accounts, two deployments

One identity per deployment (`[[account]]` in config + one browser profile
directory). A second account is a second `FB2_HOME` with its own `state/`, not a
second row in one queue — sharing a queue between identities is how the pacing
and the daily caps stop meaning anything.

## What one machine knows about its deployments

Deployments stay separate — separate folders, separate `state/`, separate queues,
separate pacing — but one machine now keeps one small record above them:
`~/.soc/ledger.db`, movable with `$SOC_LEDGER` (a container or a shared volume can
point it somewhere else; it is one file, not a folder). It stores three things:
which deployment folders this machine has actually run, keyed by the folder that
holds the config rather than by the identity name — identity names collide, folders
do not — the settings hash each of them last agreed to, and when each was last
used. Nobody deletes rows there; a folder that has moved away stays visible as
staleness instead of vanishing.

It deliberately does **not** store spend. A day's spend is counted out of each
deployment's own `spends` table, filtered by that deployment's own identity, and
the shared view reads that number instead of copying it. Copying it would create a
second answer for one fact, and the two would disagree the moment a settings change
or a half-finished day came between them — and an understated spend is how a daily
cap starts lying.

How you look at all of it is one command: `soc status-all`. It reads every
deployment the shared record knows about from that deployment's own database and
prints one line each: what it agreed to (its own consent record beside the hash
the shared index remembers, so a disagreement between the two becomes a note
rather than a ruling — the deployment's own row is what gates its sends, and this
verb has no authority to overrule it), how much it sent today and under which
kind words (echoed exactly as the platform spelled them, because reading those
words is the pack's job, and one deployment's rows really are another platform's
`push`), how many drafts are waiting on a person, and which deployments this
machine can no longer read. The read is read-only in the strict sense: a foreign
database is opened read-only and its bytes and timestamp come back unchanged, and
that is what keeps this verb from quietly becoming the second store D3 rejects.

Two answers worth knowing before they surprise you. A deployment whose database
has moved away costs exit code 1 and the reason `deployment_broken`, with
`retryable` false — a database that is not where the shared row says it is cannot
be fixed by waiting, so the answer says so plainly and names the folder to go and
run in. If the shared file itself cannot be used, whether it is absent or present
and not a database, the answer is a note with exit code 0 and you still get this
deployment's own numbers: the shared record is a courtesy, never a dependency.
Neither case ever shows an unreadable deployment's spend as zero — zero would be
indistinguishable from "sent nothing today", and an understated spend is how a
cap starts lying. The line marked `*` is the deployment you are standing in.

`soc ledger` answers a different question from `status-all`, and the two payloads
stay different on purpose: it never opens another deployment's database and reports
no spend and no drafts, so the shared record cannot become a second source for a
number a deployment owns. What it shows is the record itself — which folders the
machine has seen, when each was last used, what each last agreed to, and which rows
point at something no longer on disk. That last part is the reason it exists: rows
are never deleted, and until this verb the promise that a moved folder "stays
visible as staleness instead of vanishing" was true of the file and invisible in
the product. An agreement whose deployment was never registered is called an orphan
in both the payload and the prose, because `consent` writes an index row without
registering anything.

The two verbs judge failure differently, and that is stated rather than discovered.
For `status-all`, a deployment it cannot read is a failure: exit code 1, reason
`deployment_broken`. For `ledger`, a row whose folder has moved away is the record
behaving as designed — a note, exit code 0. Only a record that exists but cannot be
read costs exit code 1 there: when the record is the subject, no partial answer is
left. That answer deliberately offers no next verb, because nothing clears a file
that is not a database, and `doctor` would only repeat what this line already says:
it names the same path and the same remedy. (`doctor` does now carry a shared-ledger
check, added in the same round as the cap itself - so if you are standing in a
deployment and want the machine-level view without a read verb, that is the line to
read, and its threshold comes from the same place as this one's.)

Two things worth reading once, so that a surprise later is not a mystery. A
machine that has never run a verb here says `nothing registered yet`, which is an
answer and not a fault — with one exception worth knowing, because it surprised me
while writing the checks: running any verb registers the deployment you are
standing in, so `status-all` itself always sees at least that one. The empty list
belongs to the shared view read from elsewhere, not to the verb.) And if the shared file cannot be written — locked by
another process, a read-only mount, a path that is a file — the deployment carries
on anyway, and `fb2 status` prints the reason in one line: the shared record is a
courtesy to the other deployments, never a dependency of this one.

## The machine's shared daily cap

`$SOC_SOFT_CAP` says how many sends this whole machine may put on the wire today before
new AI-initiated work has to go through a person. It is an environment variable and not a
`[limits]` key, because it describes the machine: written into five deployment configs it
becomes five copies of one number, and deployments whose copies disagreed would each
enforce a different total while each believed it was enforcing the shared one. Absent
means no shared cap — the behaviour every deployment had before this existed. `0` is a
real cap, not a switch: at zero, nothing goes out that a human has not approved.

What happens, in order, at the moment a send would happen:

- **under the cap** — nothing changes, and the shared file is not even opened.
- **over the cap** — a send nobody approved is parked: the action becomes `needs_human`,
  the draft comes back into `fb2 tasks`, and its note names the shared total, the cap,
  how many deployments make up that total, and `ok <draft>` as the way back. A parked
  send costs nothing: it does not consume this platform's daily budget, and the day total
  does not grow because work was deferred.
- **a send a person approved** — runs past the shared cap on purpose (that is the escape
  a *soft* cap is obliged to leave open) and then faces this platform's own hard cap,
  untouched: the message it leaves names that cap and its number.
- **unknown** — a registered deployment whose spend cannot be read, a shared record that
  exists but will not open, or a `$SOC_SOFT_CAP` that is not a whole number. Unknown is
  not "under": what the machine can see is a floor, not the total, so an unapproved send
  is parked and the reason names what made the answer unknowable.

Read the numbers with `soc status-all` (each deployment's own today, and the sum),
`soc ledger` (the record itself, and which rows have gone stale), and `fb2 status` (this
deployment's own caps, with the shared answer in `pacer`). When a round parks something,
`fb2 step` answers rc 2 and the payload carries `drain.soft_cap_parked`; the park is also
written to the append-only audit trail as `soft_cap`, so it is recoverable after the
terminal closes. One caveat worth knowing, because it surprised the person who wrote it:
`step --json` prints the round's own dictionary flat in every voice and carries no `rc`
of its own, so the verdict lives only in the exit code (`ledger` and `status-all` do wrap
in the wrapping voices). As of the cap's own round, `doctor` lists the shared record and
the shared cap as two of its checks - 25 of them on a Facebook deployment, 24 on a PTT
one, because the selector row is the pack's question to ask and a pack that has no
browser declines to ask it. So a shared file that has gone unreadable, or a
`$SOC_SOFT_CAP` that is not a whole number, is red even in a deployment that never ran a
read verb. It does not re-decide anything: it reports `ledger.describe` and
`ledger.soft_state`, and it keeps their thresholds - absent is not unreadable, and
staleness is a note rather than a problem, which is why the doctor and `soc ledger` agree
about rc on the same row.

## Rehearse before touching Facebook

Point every binding at the offline driver and walk through a full round:

```toml
[read]  feed = "fake"   comments = "fake"   replies = "fake"   profile = "fake"
[write] comment = "fake"  reply = "fake"  post = "fake"  react = "fake"
```

`--no-send` does the same thing with the real providers: patrol, gate, queue and
pace happen, but no click. Either way `fb2 trace e<id>` shows the whole trip.

Consent makes that rehearsal the default rather than a flag somebody has to
remember: with no agreement on record the deployment patrols, drafts, gates,
queues and paces, and every action records `no-send(dry run):<provider>:<kind>`.
`fb2 consent show` prints what it would do and what has already happened under
those settings; `fb2 consent grant` is a person deciding, and a guarded change
after that asks again with the difference spelled out.

For the machine itself — install, the login window, selector drift measured by
`fb2 x-probe`, what Facebook's checkpoint wording says *today*, and what to watch
in the first two days of real sends — there is an order to do it in and blanks to
fill in: **docs/live-check.md**. The offline suite cannot prove any of that, and
says so.

## Moving the deployment

`fb2 init` only creates state — there is no migration from the old `army.db` on
purpose. To move: stop the rounds (`fb2 pause` first if anything is mid-flight),
copy `state/`, run `fb2 doctor` on the new machine. The browser profile lives in
`state/profiles/<id>` and travels with it; if the session died, `fb2 login`
again on the machine that will run the browser.

Check `[tz]` on the new machine, and check it against the clock you want the
account to live on. Caps, `active_hours`, the read budget and the digest hour
all follow `[tz]`, not the host: a UTC VM with `tz = "Asia/Taipei"` kept is
correct (the account keeps Taipei hours), and it is only the host clock that
changes. A deployment whose `[tz]` was quietly edited to match a UTC host has
an account that starts sending at 02:00 Taipei and stops mid-evening.

`config/config.toml` is the commented file a human owns; `config/local.toml`
sits beside it and contains only what the tool's own verbs have set (`fb2
config set`, `fb2 onboard`, `fb2 consent grant`). Copy both: the second is the
machine-written layer, and `fb2 config explain <key>` is how you find out which
of the two a value is coming from without diffing them by hand. Deleting
`local.toml` is safe — everything falls back to `config.toml` — and it is why no
verb ever rewrites the commented file: `tomllib` cannot write TOML, so the
alternative was losing the explanations that make the file worth reading.

The consent record hashes paths **relative** to the folders that own them, so
moving `state/` (or the whole repo, or a VM mount) does not look like a guarded
settings change and does not put the day's sends on hold. If a consent change
ever says it is blocked on a path you did not touch, that is a bug worth
reporting, not a thing to work around.

`state/` only grows unless `[retention]` says otherwise, so a round runs the
sweeps at most once a day and writes what it removed into `work.jsonl`.
`fb2 db tables` shows what the history costs today; `fb2 db prune --dry-run`
shows the bill before you accept it. An old event loses its raw payload but
keeps its skeleton row — who, in which container, when, what text — so `fb2
find` and `fb2 trace e<id>` still answer questions about a three-month-old
thread; only settled drafts are deleted; and `audit.jsonl`, the stream the
pacing proof is computed from, is trimmed last. There is no `db restore` verb:
a deployment is a folder, so a restore is copying the folder back.

## What not to do

- Do not edit `state/` by hand. `fb2 trace`, `status`, `pending`, `scope` exist
  because they know the schema; a hand-edit teaches you something the next
  version will contradict.
- Do not put absolute paths in `config/` or in a persona file.
- Do not add a second scheduler (a shell loop, a per-provider sleep, a second
  queue). Everything about tempo lives in one pacer.
- Do not "fix" DOM drift by editing code at 2am: `fb2 x-probe <url>` measures,
  `config/selectors.toml` overrides, `fb2 doctor --online` verifies.

## Tests (offline, no browser, no network)

```bash
python -m pytest -q          # 59 offline checks: 24 scenarios + 9 wiring + 9 verbs
                             # + 11 operator/data + 6 consent
```

They are the contract. If one of them starts failing, it is a behaviour change
worth arguing about, not a flaky test to loosen — `docs/PROTOCOL.md` §13 lists
what they guard.

The boundary is honest and specific. Two verbs have no coverage: `login` and
`x-probe`, both of which need a real Chromium profile and a logged-in
Facebook — the one part of the system an offline suite cannot reach. Prove
those two on the machine that will run the browser (`fb2 doctor --online`,
then `fb2 x-probe <url>`). Everything else runs here against the `fake`
provider, *including the failure paths that decide what a bad day looks
like*: a write that needs a human, a temporary block (identity cooldown,
reason preserved, no retry attempts burned), a permanent refusal (dropped,
and the event left for someone else to answer), an unverifiable send (no
blind retry, because the reply may already be on the page), a read that
fails, the daily read budget, a second scheduler colliding on the lock, the
three Facebook walls (checkpoint / block banner / login) told apart, and a
binding whose provider cannot serve it.

The mechanisms added in this pass are covered too, because an uncovered
behaviour is one that quietly rots: the consent ledger end to end (no record
means nothing is clicked, one grant releases the same pipeline, a guarded
change puts it back on hold with the difference printed as `40 -> 400`, a
non-guarded knob never holds a send, revoke stops it again, and every
transition is in the ledger); `fb2 onboard`'s one-call, idempotent setup with
the rehearsal switch kept separate from the agreement; the cold verbs
(`find`'s filters and its announcements of the ones it could not apply, `log`'
streams and vocabulary, `db tables/prune/vacuum/backup/sql` including the
read-only guard and the prune that keeps a thread traceable after clearing the
payload, `config set/explain/unset/diff` with the local layer honoured and the
commented file never rewritten, `notable export/import/suggest` with the
evidence surviving the round trip and an invented status refused); and the
config registry catching an invented key, a wrong type, a bad timezone and a
binding to a provider that does not exist.
