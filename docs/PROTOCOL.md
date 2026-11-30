# fb2 protocol — the contract between the core and the brain

Version 2.0. One distribution, one SQLite, one queue, one pacer. The rule that
explains the rest: **fb2 contains no model.** Every judgement arrives from
outside as an answer to a work order; every action leaves through the paced
queue. If a behaviour looks magical, it is either the gate or the pacer, and
both are deterministic code you can read.

## 1. The round

`fb2 step` performs, in this order, holding `state/.lock` for the whole round:

1. **patrol** (`scout`): read each in-scope container when its own patrol timer
   is due, normalize rows to canonical events, open a `triage` order per new
   event. Timers are lognormal per container, plus a jittered delay between
   fetches inside one patrol, plus an active-hours window — so the account does
   not look like it runs on a cron hour.
2. **reconcile**: any open event with no work order gets one. A patrol that
   died mid-round, or an imported row, must not sit there unread forever.
3. **expire**: events older than `[gate] reply_window_h` close themselves,
   along with their open orders.
4. **drain**: the pacer sends whatever is due — at most one action per gap
   sample, and it *defers* rather than sleeping: when nothing is due, the
   round returns immediately and tells you when the next send is (`waiting_for`).
5. **sync**: queue results fold back into drafts and events (`sent`, `failed`,
   `needs_human`), and only a *successful* send writes to the dedup memory.
6. **findings + digest**: the risk officer lists what looks wrong (data only —
   it never lowers a cap or resumes on its own) and opens a `risk` job, which
   is how a finding reaches you. The digest reaches you a different way: once a
   day at `[digest] hour` it rides inside the round's own `digest` field, and
   `fb2 digest` prints it again on demand. It is not a job and nothing will
   ever ask you to answer it, so an agent that waits for a job never tells the
   user anything that day.
7. **emit**: notifications are printed/handed over; they stay `pending` until
   someone `fb2 ack`s them.
8. **orders**: the open jobs, with their prompts, are the round's payload.

`watch` = the same round in a loop. There is no daemon, no second scheduler and
no "should this be a cron job?" debate: the pacer's state lives in the queue
database, so a new process picking up `step` continues the same tempo.

## 2. Verbs

Twenty-eight top-level verbs (`fb2 --help`), plus sub-commands under
`scope`/`persona`/`goal`/`notable`/`db`/`config`/`consent`; the old tool's 64
subcommands collapsed into these. The daily loop uses five of them.
Any verb that is not on the hot path or the setup list below is a cold verb:
if an agent finds itself reaching for it every round, the abstraction is wrong.

Daily hot path (five or fewer per round):

| verb | what it does |
|---|---|
| `step [--json] [--no-scout] [--no-drain] [--max N] [--no-lock]` | one round |
| `tasks [--kind K] [--limit N]` | the open work orders |
| `answer <id> --verdict V --text T --reason R [--notable-status S --evidence E]` | the only way the brain talks to the core |
| `pending` / `ok <draft> [--edit]` / `no <draft> --reason` | approvals, as data |
| `ack [ids…] [--all]` | confirm you delivered the notifications |

Observation: `status`, `trace <id>`, `risk`, `digest`, `pause`, `resume`.
Setup: `init`, `doctor [--online]`, `login`, `x-probe <url>`, `scope add|list|on|off|risk`,
`persona list|use|show|new|style`, `goal set|show`,
`notable check|upsert|list|seed|delete|merge|export|import|suggest` —
`upsert` refuses a verdict without `--evidence`, `merge` folds two display
names of the same person into one surviving record, `delete` releases the
safety net so their next event may auto-send again, `export`/`import` carry the
table between deployments with the evidence intact (an import refuses a row
whose status was typed wrong instead of storing a guess as a verdict), and
`suggest` counts and quotes the authors who keep showing up — whether one of
them is a public figure stays the user's decision, so a suggestion is never
applied by itself.

Operator (cold verbs, used *between* rounds rather than inside one): `find
<text|url>` (what was seen — events, our own drafts, what went out; a url
searches back to the event it belongs to), `log` (the append-only streams as
data; `--events` prints the vocabulary so nobody has to guess event names),
`db tables|prune|vacuum|backup|sql`, `config show|set|unset|explain|diff`,
`consent show|grant|revoke|history`, `onboard`. They are cold on purpose: they
report and change the deployment, they do not run the round.
Everything accepts `--json`; every verb accepts the deployment flags
`--config/--state/--data/--no-send` and the output-voice flag `--dialect
fb2|ptt|core` (§3). The *flags* of the cold verbs live in
`fb2 <verb> --help`, and that is the contract: this document pins the hot
path, the setup verbs and the semantics, not two dozen one-off flags. Two of
them matter anyway: `step --watch --cycles N` stops after N rounds and
`--cycle-cap S` caps one wait (default 900 s) so a stalled watch cannot sleep
the day away.

### 2a. The settings layer

`config/config.toml` is the commented, human-owned file and `config/local.toml`
sits beside it holding only what the tool's own verbs have set. `tomllib` is
read-only, so a verb that "edited the config" would have rewritten the file and
taken the explanations with it; layering (local > config > built-in defaults,
tables merged key by key) keeps both, and deleting `local.toml` is safe — every
setting falls back. `fb2 config explain <key>` answers the four questions that
used to need a code read: what the knob does, which module reads it, which
layer supplies the value you are looking at, and whether changing it will need
your agreement again. `fb2 config set` refuses a key that does not exist
(naming the one you probably meant) or a value of the wrong type, and a knob
that is documented but not wired says so out loud — a dial attached to nothing
is worse than no dial. `soc/core/knobs.py` is the single registry those answers come
from, so the shipped file, `fb2 doctor`, `config explain` and the consent
fingerprint cannot drift into four different stories. A **platform pack** may
contribute dials of its own (⑥) — see §5 for the rules and for why the section is
the pack's id; they arrive through the same registry, so nothing here has to know
a platform name, and `explain` says whose dial it is and whether this deployment
is on that platform.

A written value that the loader cannot use stops the run, and it stops *at the
file*: `raise SystemExit` inside the loader was replaced (⑤) by a `ConfigError`
that `main` reports, which changed three things a library deciding a CLI's shape
could not decide — the exit number now comes from the voice's mapping table rather
than from an implicit default, the reason the run stopped is a word
(`config_type`, which no contract confuses with a rate limit, so nobody retries a
person's edit forever), and a caller that asked for a JSON envelope finally gets
one. The message itself is unchanged and names the key,
`[limits]: daily_comment_cap = 'lots' is not a whole number`, because somebody
who has read that line before has to recognise it rather than parse a sentence
added at another layer. The pacer's numbers are turned into numbers at load for
the same reason `[limits] active_hours` already was — better to die at load than
at the first drain, and a cap read as `int()` at the point of use failed in a
round, after consent, possibly after something had already gone out.

Two of the doors into this registry used to keep their own hand-maintained list of
sections, and both lists were missing the section being added: `allowed()` derived
a section's legal keys from a shipped default table, so a section whose values live
on the loaded `Config` (`[platform]`, `[output]`) reported having no keys at all, and
`config show` enumerated a hard-coded tuple that could not see the platform dial or
the output voice. Both now derive from the registry, and
`tests/test_core_result.py` walks every documented key through every door —
`find_path`, `allowed`, `explain`, `show` — because the list that is missing is
always the one being added.

### 2b. Consent: who says it may be clicked

`[consent] require = true` is the operator's brake, enforced in the core and
not in a prompt: there is no model and no browser session behind it, and `fb2
consent grant` is a person agreeing to a printed list. Until that record
exists the deployment **rehearses** — patrol, gate, draft, queue and pacing all
run, the queue drains, and each action's result records
`no-send(dry run):<provider>:<kind>`, the same marker `--no-send` has always
written, so one rule covers both. `step`, `status` and `doctor` each say the
deployment is on a dry run and why, and `risk` lists it as a finding: an agent
cannot mistake a rehearsal for work that went out, and cannot miss why nothing
went out.

`fb2 consent show` prints the agreement and, when a guarded setting moved after
it was made, the difference as

```
limits.daily_comment_cap: 40 -> 400   GUARDED   how many replies may go out per day
```

rather than "settings changed — agree again?". Guarded means the knob decides
what may be sent, or where: caps, gaps, the active window, weekend rest, the
bindings, the scope, the persona, the goal, `no_send` itself, and the consent
policy. Non-guarded knobs — the digest hour, notification batching, retention
days — never hold a send, because a ledger that cries wolf gets waved through
and then stops meaning anything.

`fb2 consent revoke` puts it back on rehearsal, with a note and a timestamp.
`state/consent.jsonl` is the paper trail of who agreed to what, when, and under
which hash, and `fb2 log --stream consent` reads it like any other stream.
Paths inside the deployment are hashed relative to their own folders, so
copying `state/` to another machine is a move, not a settings change, and does
not put the sends on hold by accident.

### 2c. How long anything is kept

`state/` only grows unless `[retention]` says otherwise, so a round runs the
sweeps at most once a day (on the day `[tz]` says it is), writes what it
removed into `work.jsonl`, and `fb2 status` reports the size against
`[retention] max_db_mb`. Pruning is deliberately conservative: an event older
than `events_days` loses its raw payload but keeps its skeleton row — who, in
which container, when, what text — so `fb2 find` and `fb2 trace e<id>` still
work months later; drafts are deleted only once settled; and `audit.jsonl`,
the stream `gap_audit_cv` is computed from and the evidence a pacing claim
rests on, is trimmed last. `fb2 db tables` sizes it, `fb2 db prune --dry-run`
shows the bill before you accept it, and `fb2 db sql` is read-only by guard: a
statement must start with SELECT / WITH / PRAGMA, one statement at a time, and
`PRAGMA x = y` is refused because it writes. `fb2 db backup <file>` is a door
out, not a promise back in: restoring a deployment means copying the folder,
logins, personas and the consent ledger included.

## 3. Exit codes, and the voice they are spoken in

The core answers one thing — *what happened* — and a per-platform table decides what
number that becomes, because the platforms' own contracts do not agree about the
numbers. `fb2 status --json` prints the mapping as `output.rc_table`; the code behind
it is `soc/core/dialect.py::TABLE`, and
`tests/test_core_result.py::test_the_table_is_the_only_thing_allowed_to_pick_a_number`
is the fence. The column order below is the order that test asserts, and every core rc
has a row: a hole in the table raises rather than answering with 0, because a caller
that pipes two platforms together would otherwise read "success" out of a code nobody
chose.

| core rc | meaning | fb2 | PTT | core | what the caller does |
|---:|---|---:|---:|---:|---|
| 0 | fine. `answer` on an already-answered order is idempotent: rc 0 with the same data, never a second draft | 0 | 0 | 0 | continue |
| 1 | soft failure: config/precondition failure, or the lock is held by another round | 1 | 1 | 1 | fix it; do not retry blindly |
| 2 | a human has to decide: a gate hold, a scope refusal, a platform `block`, a provider that stopped | 2 | 2 | 2 | tell a human, stop retrying that object |
| 3 | transient: network, 5xx, rate limited | **1** with `backoff_hint_s` | **3** | 3 | one operation means "give up and tell someone" over here and "degraded, back off, retry" over there |
| 4 | you asked wrong: unknown verb/flag/key, value out of range, value that fails its declared choices | **1** | **4** | 4 | fix the ask; retrying it unchanged fails identically |
| 5 | today's read allowance is spent | **5** | **1** with `next_action` | 5 | stop reading today; sends are unaffected |

`--dialect core` means no mapping: the core number *is* the exit code, and the payload
says so (`mapping` begins with `none`). fb2's four numbers (0/1/2/5) are what the
shipped accent has always meant, and the identity rows plus the two rows fb2 has no
code for — 3 and 4, both answered 1 — are why the tests, the skill files and every
cron line written against this tool keep working.

### The rc language layer (M0.2 ⑤)

`result.CoreResult` is what a verb returns now: a core rc, a reason code from one
closed table (`result.REASONS`), a message, a structured `next_action`, `warnings`,
`backoff_hint_s`, and the two flags `retryable` and `human_job`. The reason code picks
the core rc — a call site cannot overrule it and get away with it, `ValueError` names
both sides when they disagree — and only `dialect.exit_code()` picks the process
number, by voice.

**Three voices, one operation.** `fb2 status` and a PTT deployment's `status` are the
same operation written in two contracts that disagree about rc 3, 4 and 5, and
`--dialect core` is the neutral shape for a caller watching several platforms at once.
fb2's payload is deliberately *not* re-wrapped: a flag whose help says it chooses a
voice must not re-nest `json["pending_drafts"]` for every reader that exists today.
The wrapping voices wrap every verb — PTT's
`{ok, command, meta, data, warning, next_action}`, with rc kept out of the body where
its contract has always read it from the exit code, and the neutral
`{ok, rc, verb, reason_code, mapping, data, error{…}}`. A failed verdict keeps its
`data`: a caller that switches voice should get the same facts in a different shape,
never fewer facts.

**Who chooses the voice, in order:** `--dialect`, then `$SOC_DIALECT`, then
`[output] dialect` in the layered config, then the console script's own voice, then
the active platform pack's `voice`, then fb2. The distribution ships three names —
`fb2`, `ptt`, `soc` — and each is a voice claim made before any file is read: typing
`ptt` is somebody asking for PTT's accent on purpose, while a line in config.toml is
a standing decision and therefore outranks a script name. `python -m soc.core` claims
**no** accent of its own, deliberately: a module run is not a name typed at a prompt,
so with nothing in the file and nothing exported it answers in whatever accent the
pack declares — which is the only reason a pack's `voice` field still has a job to
do, and `fb2 status --json` on such a deployment prints `output.chosen_by` naming the
pack, not a script. A fourth voice would be the pack's own (`soc/platforms/...`),
and a pack that invents one is refused when it loads.
`status --json` prints `output.voice` and `output.chosen_by`, so a reader never has to
diff two payloads to work out why the shape changed; ③ made the neighbouring mistake
with `platform_source`, where a built-in default read like a human decision. Switching
`[platform] id` switches the accent with it, which is the point — a PTT deployment
answering in fb2's numbers is ③'s container-grammar leak one layer up — and it
is also the breakage that hits tooling written against the old shape, which is
what the one-line `[output] dialect = "fb2"` override is for.

A voice name typed at the command line is refused outright, because the person who
typed it is standing there and nothing else answers their question. A voice name
*written in config.toml* falls back to the next usable voice and says so — in a
problem line on stderr, in `status.output.refused`, in `doctor`'s `output voice` check
and in `config_problems` — because otherwise one typo in one line bricks the tool
whose whole job is reporting typos, and `config set` becomes unusable for
repairing it.

**The envelope and the exit code are one decision.** `status` used to print a
healthy-looking payload and exit 1; `doctor` printed its report and only then chose 0
or 1 from a different value. Under a wrapping voice that meant `{ok: true}` next to
rc 1, which is exactly what an automated caller trusts. The verbs that report a state
of health — `doctor`, `status`, `pending`, `step` — return their verdict, and one
value builds the printed envelope and sets the exit number. The remaining verbs
either print and succeed, or fail through `die()`, which renders the failure in the voice in force;
`dialect.printed()` keeps it to one document per run, because a reader parses the first
document on stdout, and the first one says the run went fine.

**The vocabulary.** A reason code is the only thing that says *what* happened: rc 1 has
always covered "bad argument", "no such container" and "this deployment is not set
up", and those three want different responses. `status`, digests and (in M3) a central
inbox group by reason rather than by a number. `die()` keeps its legacy `code`
argument — every one of its 35 sites passes 1 or nothing, and under fb2 the mapping is
the identity — and takes an optional `reason=` for the sites where the reason is
certain without parsing prose: `unknown scope action` is "you asked wrong" in every
platform's language, `no container 7` is "not found", and the platform's own dialect
then answers 4 or 1 accordingly. A `die(str(e), 1)` beside a caught exception keeps the
broad reading and *says* `precondition`, rather than inventing a precision the message
cannot support.

**A usage error stopped wearing a human's code.** This section always promised "a bad
verb or flag dies loudly with rc 1 and one line"; argparse was exiting with its own 2,
and 2 in fb2's language means *a human has to decide*. A caller that followed the
documented meaning phoned somebody over a typo, and one that retried anything nonzero
retried a typo forever. A bad verb or flag is now rc 1 for fb2 and rc 4 for PTT, with
`usage_verb` / `usage_parse` / `usage_argument` saying which kind of ask went wrong.
`-h` and `--version` still exit 0 on stdout, because those two argparse exits are
answers rather than complaints.

A usage failure is the one answer no verb produced: argparse stops the run before the
voice ladder can read the config, before a pack is loaded, before anything exists to
report. So `main` asks the same table for the number, using only the layers that need
no file (`--dialect`, then `$SOC_DIALECT`, then the name of the command that was
typed — a script name is known before any file is opened, so it is one of these
layers too; the module spelling contributes none and falls back to fb2), and the
broken layer is deliberately *not* the one that defines the number — a failure to pick
an accent cannot be described in that accent. The stream follows the voice: fb2 keeps
its old shape exactly (empty stdout, argparse's line on stderr, an exit number), while
a voice that carries its failures on stdout puts one there even for this case, in JSON
if `--json` was asked for. That last part is not decoration. Prose on stdout is exactly
where a caller that asked for machine-readable output dies, and it was the shape this
tool shipped for one build before the test that now pins it caught it.

The shipped voice is a declared property of a platform pack (`voice` in its manifest,
validated when the pack loads — a pack that invents an accent is refusing to say what
its exit codes mean), and `doctor`'s `output voice` check warns when nobody declared
one: a pack that has a contract for exit codes and payload shape but has not said so is
a pack whose callers will read fb2's table while believing they got their own.

**What a sentence tells you to type (M2).** A recommendation the core prints
names a command, and the name belongs to the voice: `consent show`,
`persona use`. Those sentences are mostly module-level constants, and a constant
cannot ask `dialect.prog()` while the module is loading — no config file has
named a voice yet. Ask at import and fb2's name is frozen forever, which is what
a `ptt` deployment was getting: measured, ten times in one `doctor` run — `fb2
persona use`, `fb2 scope add`, `fb2 consent grant` — an answer written in ptt
with an fb2 instruction stapled on the end. So a sentence writes the placeholder
`%PROG%` and `dialect.expand()` fills it at the moment of printing: in a human
line, in a JSON payload at any depth, and in the single line `die()` writes to
stderr. Under the shipped voice the replacement is the identity, so an fb2
deployment reads the commands it always read, character for character. The
placeholder cannot reach argparse's own `--help`, which argparse prints itself;
those strings must be built from the `prog` argument, and every file still
naming fb2 in what it recommends is registered by name, count and reason in
`tests/test_platform_packs.py` (`PROG_CLEAN` / `PROG_DEBT`), which fails both
when the debt grows and when a row outlives it.

## 4. Work orders

`triage` → `gen` is the pipeline; `notables` and `risk` are side jobs.
At most one open order per `(kind, event_id)`; answering closes it. A `no`
(rejected draft) reopens the `gen` order with the operator's reason as the
rewrite instruction and bumps `attempt`; after `[work] max_send_attempts` UI
failures the object goes `dropped` rather than refreshing forever.
Refusals (`soc/core/refusals.py`) detect the "我是 AI/機器人" family of replies in
English and Chinese and escalate the ladder instead of resending the same text.

Payloads carry `order_id`, `order_kind`, `answer_with`, and for `gen` the
rendered `prompt`, `persona`, `goal`, `notable_status`. Regenerated live at read
time, so `fb2 persona use` changes what the next answer sees without touching
history.

The prompt names things out loud - "you see a {post} (from {place})", "someone
replied under your {comment}", "output only the {comment} itself" - and those
nouns come from `packs.nouns()`, i.e. from the platform pack (M2). While the core
owned them it spoke one platform everywhere: measured, a PTT deployment was told
its post came from a 粉絲團/社團, and its writing discipline was headed 「留言紀律」.
A pack that declares nothing falls back to generic words (`發言`/`發文`, and its own
`display_name` for the place) rather than to the default platform's vocabulary -
silence must not be rewarded with someone else's nouns. `tests/test_platform_packs.py`
scans the core's executable strings for the four display nouns (粉絲團, 社團, 貼文,
留言), so the engine cannot quietly re-grow them.

## 5. Rows, dual references, and providers

Every read provider returns canonical rows:
`kind, author, text, url, external_id, container, person_url, ts, time_label,
marker, respond_to, raw`, where `kind ∈ post|comment|reply_to_self|
notification|person`.

**Dual reference**: a row carries *both* `url` and `external_id`. A browser
writer needs the URL; an API writer needs the ID. A provider that cannot act on
what a row gives it must say so — it does not get to quietly pick the other
one. `container` collapses deep permalinks to the container
(`groups/<gid>`, `page/<handle>`, `profile/<id>`, `pages/<id>`, `other/<section>`,
`home`); bare utility pages (`story.php`, `photo.php`) are deliberately *not*
containers.

That list is **one platform's answer, not the engine's**. Since M0.2 ③ the bound
pack owns the whole grammar — how a target becomes a container key, what a scope
entry may name at all, what kind of container a key is, and where a URL keeps
its ids (`soc/core/packs.py`, selected by `[platform] id`; the Facebook answers
live in `soc/platforms/facebook/containers.py`). Read with this grammar, a
PTT-shaped target is not an error but a confident wrong answer:
`https://www.ptt.cc/bbs/Gossiping/M.1…html` becomes `other/host:ptt.cc` — the
entire site inside one container, so the guard could never say "this board
only", the per-container patrol timer and read pacing would be board-blind, and
`find --container` could not name a board. That is why a platform cannot borrow
another platform's keys, and why the pack's own `container_samples()` are run as
a load-time law (`container_key` must be idempotent, `container_key("")` must
stay empty, an unshaped key must be refused rather than classified).

A pack also owns its **settings** (M0.2 ⑥), and the section is the pack's own id:
`[ptt] min_push_gap_s`, `[fake] require_board_prefix`. `knobs()` returns
`{section: {key: entry}}`, and a pack builds entries with
`knobs.pack_knob(section, key, type, why, guarded=…, default=…, source=…)`, which
is checked when the pack loads: the section must be the pack's own id (so no pack
can move another platform's send cap, or park a dial inside `[limits]`); a key is
one word, because a knob is spelled `ptt.min_push_gap_s`; the type must be one the
registry knows; **the pack's own default must satisfy its own type** (a shipped
default that fails its type would make every fresh deployment report a config
problem it did not cause); and the reader string must name a path inside
`soc/platforms/<id>/`, because `config explain` points a reader at the code that
obeys the dial and that pointer has to be true. The default belongs to the pack
for the same reason a text limit does (④): a number the core invents for a
platform it has never met is a number nobody agreed to.

Everything else stays the core's, and the pack gets it for free — `config
explain`, `config set`, `config show`, type validation, `doctor`,
`status.platform.knobs`, the top-level-key check (writing `[ptt]` is not a typo),
and consent: marking a knob `guarded` puts it into the same snapshot, the same
`30 -> 45` diff screen and the same dry-run brake as `[limits] daily_comment_cap`.
That is what ⑥ is for — not a second settings system for packs, but the one
system reaching a knob the core has never heard of. Two failure modes are
reported instead of inherited: a written value that fails its type is named in
`config_problems` and the pack falls back to its own default ("the platform reads
nothing when one of its lines is broken" is indistinguishable from a platform with
nothing to do), and a pack section belonging to a platform this deployment is not
on is reported as valid settings that do nothing here. The last one is worth the
sentence: because the knob *is* documented, `explain` will answer for it, so an
operator who wrote `[novel]` under `[platform] id = facebook` would otherwise get
no complaint at all and go away believing the settings were installed.

And an ability the manifest does not expose does not exist. `packs.resolve` checks
the module the spec points at: an optional hook (`text_limits`, `gate_atoms`,
`knobs`) defined in the module but not on the loaded manifest raises at load.
That law exists because ④'s `text_limits()` was written at module level beside
the manifest class in **both** built-in packs, so `getattr` answered "absent",
the engine never saw the limit, and the suite stayed green — every pacing test
registers its own fixture pack, so nobody ever asked whether the shipped pack's
contribution was wired. A claim in a file and a behaviour in another file, with
nobody required to compare them, is the same leak ③ found in the container
grammar; it just moved to a friendlier place.

A registered pack the core has never met now exists: `ptt`, chosen through
`[platform] id` exactly like `facebook` and `fake`, and it owns the same four
things, each under the law that added it. The grammar (③): `board/<name>`,
`user/<u>`, `other/aid:…`, fifteen `container_samples()` that each satisfy ③'s
fixed-point law, and a foreign host coming back as unaddressable rather than as
one enormous container. Its voice (⑤): the PTT envelope and its rc 0/1/2/3/4.
Its dials (⑥): seven — `min_push_gap_s` 30, `min_post_gap_s` 600,
`max_push_bytes` 42, `max_title_bytes` 44, `require_board_prefix`,
`require_read_back`, `send_caps` — four of them guarded (`min_push_gap_s`,
`min_post_gap_s`, `max_push_bytes`, `require_read_back`) and therefore inside
the consent snapshot, three deliberately not, and every number copied out of the
frozen reference rather than invented here. Its physics (④): `text_limits` in
the unit the site measures, push and comment at **42 big5 bytes** and `default`
at 20000 — which is why a rejection names the unit the report names ("50 big5
bytes", and how many Chinese characters fit in 42) — and the namespaced atoms
beside it: 18 atoms in force on a PTT deployment, 11 core and 7 from `ptt`, 6
able to answer `block`.

`pace_class()` is a fifth contribution, new to this law: 9 write kinds, 發文
`immediate` (an article does not ride the lognormal clock) and every
irreversible kind opening at `hold`. Stated plainly, not implied — because a
promise a reader has to infer is the leak ③ and ⑥ were about:
**`pace_class()` and the `[ptt]` numbers are declared and not yet consumed by
the core.** The core validates that `pace_class` is callable and then never
asks it; nothing reads `min_push_gap_s`, `min_post_gap_s` or `send_caps` when it
decides when a send may leave; and `[ptt] send_caps` sits beside the core's own
`[limits] send_caps` without outranking it. The byte limits *are* obeyed,
because ④ turns them into atoms at load — the distinction is not pedantry, so
the pack says it out loud in its module and in the hook's own docstring, and
here, instead of letting a number in a file read like a behaviour. And the
extensibility claim M1 exists to test, in one sentence: the core gained exactly
**one generic line** — `"pace_class"` added to `packs.OPTIONAL_CALLABLES`, so
the load-time law checks it is callable the way it checks `text_limits`,
`gate_atoms` and `knobs` — and no platform vocabulary anywhere else: no board,
no big5, no 42.

Bindings are per purpose, never global:

```toml
[read]   feed = "browser"   comments = "browser"   replies = "browser"   profile = "browser"
[write]  comment = "browser"  reply = "browser"  post = "api"  react = "browser"
```

Providers are Python entry-points (`fb2.readers`, `fb2.writers`,
`fb2.notifiers`, plus the `soc.*` groups this distribution reads first);
built-ins are `browser`, `api`, `file_import`, `fake` (readers) and `browser`,
`api`, `fake` (writers), and a registered pack may add its own: `ptt_file`
(offline rows) and `ptt` (PyPtt) arrive with the PTT pack in M1-b, resolved
through the same registry as every other provider. **No silent fallback**: a
purpose bound to a provider that cannot serve it is a `doctor` failure, because
an unnoticed substitution shows up later as "why did half the replies stop?"
— and the two PTT readers claim only `feed` and `comments` on purpose, so
binding `replies` or `profile` to them is exactly that failure rather than a
table of rows nobody fetched.

## 6. Gate

`evaluate()` answers one of three things, and they are not three strengths of the
same knob — they are three different questions asked of three different parties:

| answer | whose answer | what happens |
|---|---|---|
| `tier` | the operator's preference: this one may go out on its own | queued, after-the-fact notification |
| `hold` | the operator's brake: I want to see it first | `pending`, then `ok`/`no` |
| `block` | **the site's physics**: it will not take this text as written | draft saved `needs_human` with `gate=block`, event stays (`decision=platform_block`), a notification of its own, `rc 2` back to the writer — and **no queue entry**, so no attempt, no risk mark, no send |

Atoms are where this vocabulary lives — `soc/core/atoms.py`, the only place that
knows it. Every gate condition is a registered atom (name, whether it can answer
`block`, and the fix a writer can act on). `[[rule]] when = [...]` may name only a
registered atom; a typo is now a config problem (`status`/`doctor` say so, `config
set` refuses) instead of a rule that silently never fires. Two parameterised atoms
carry custom text: `text_contains:<fragment>`, `author_contains:<fragment>`.

Built-in holds that no rule can cancel: over `[gate] max_auto_len`, a confirmed
`notable`, a first-seen author under `[gate] hold_first_seen_author`, and an author
already `watch`ed. A `notable` can never be auto-replied, whatever a model
predicted.

**A rule may cancel the operator's brake. It cannot cancel the site.** `[[rule]]` is
an operator preference, and a preference can lift its own brake (`then.gate =
"tier"` sends a `hold` anyway) but not a measurement. On a rule hit the gate still
asks the active pack once, and the reasons gain a line — *"[[rule]] <name> asked for
`tier`; the platform refuses this text as written, and a rule cannot cancel that"* —
so the hit stays on the record while the site's answer wins. Rules can never
contribute a `block`: they cannot make physics.

**`block` comes from the pack, never from the core.** A platform pack declares its
own rules with `text_limits()` (per action kind: characters or bytes) and
`gate_atoms()` (declarative or a predicate). Generated limit atoms are named
`<platform>.over_<kind>_limit`, and pack atoms are always namespaced — a pack can
never redefine a core atom, or one platform would edit another one's gate. The core
never guesses a platform's physics: Facebook declares no text limits (its real limits
are far above `max_draft_len`, so a limit that could never fire would be noise that
occupies `status` and misleads an agent), which is why `doctor`'s `gate atoms` check
says plainly that nothing in this deployment can currently answer `block`.

**A check that cannot run is never a green light.** A missing codec (an east-asian
byte count needs one), an atom that raises, or a condition the ctx cannot answer
becomes a `hold` that says so, and platform findings move a verdict in the strict
*direction only*. This is the rule that keeps a policy from quietly ceasing to be
checkable: a hole in a limit is where a 42-byte surprise lives.

**A human may force, with a reason.** `fb2 ok <id> --force` overrides a `block`
unless `[gate] allow_block_override = false`, and it is written everywhere a person
reads later: `drafts.note` (`forced past <atom> by operator`), the `ok` payload
(`forced_past`, plus the trim measurement), the notification, `pending`, and `trace`.
That knob is about who gets the last word, not about whether the rule exists — no
knob can create or remove a pack's rule.

**The platform is asked twice**: once before an answer lands, and once again right
before the text a human has just approved or edited goes out (after the humanizer
has rewritten it). The second ask is not ceremony: the `--edit` that turns 26
characters into 42 invalidates the previous judgement one second old, and the next
thing `ok` does is schedule a real send attempt.

**Words that used to mean the opposite.** `then.gate` accepts `tier` and `hold` —
or the synonyms an operator naturally reaches for, normalized on the way in
(`approval`→`hold`, `auto`→`tier`, `pending`/`wait`/`queue`/`send` likewise). A
shipped-style `gate = "approval"` used to be read as *neither*, which fell through
to the default of "as the gate decided": the operator asked for a human and the tool
called it auto-send. Writing `block` there, or inventing `maybe`, is now a config
problem rather than a coin flip. A rule whose spelling was legal but meant the
opposite is the expensive kind of bug: it works, quietly, in the wrong direction.

## 7. Pacer

One queue, one pacer, one identity. Gaps are lognormal
(`[limits] median_gap_s`, `gap_sigma`, `gap_floor_s`), inside `[limits]
active_hours`, with `hourly_soft_cap` and `daily_comment_cap`, a cooldown on
`Blocked`, and `weekend_rest`. A window **includes the minute it names**:
`09:00-17:00` admits 17:00:30 and closes at 17:01, and the shipped
`00:00-23:59` is therefore genuinely all day. It used to be all day except one
minute a day — the comparison ran against `23:59:00` with a strict `<`, so work
due at 23:59:30 was pushed to tomorrow's opening plus 60-1800 s of jitter,
quietly, while `describe()` and `doctor` both insisted the window was open. That
is the same reading a range has everywhere else here (`daily_comment_cap = 40`
admits the 40th send, it does not refuse it), and it is why the boundary is
asserted at :00, :30 and :59 rather than at a round minute.
Nothing in a provider's `send()` sleeps; tempo is decided before the click.

`gap_audit_cv` is the coefficient of variation of the gaps between `done` lines
in `state/audit.jsonl`, and it is a **production instrument**: it answers "do
these sends look machine-even to someone watching this box?", and below 0.5
`risk` says so in words. Reading it off 19-20 real gaps is also the reason an
old acceptance check was a coin flip — the standard error of a CV estimate at
n≈19 for `gap_sigma = 0.7` is about `CV*sqrt((1+2*sigma^2)/(2*(n-1)))` ≈ 0.2-0.3,
so the estimate landed anywhere from 0.312 to 0.710 across runs and machines and
the bound sat *under* the 0.795 that sigma implies. The distribution claim now
lives where n supports it (`tests/test_pacing_distribution.py`: 20 000 draws,
standard error ≈ 0.005, plus the same-seed reproducibility and the floor's own
test), and the end-to-end check (`tests/test_acceptance.py`) keeps the claims 20
sends can carry: everything eventually leaves, the pacer *holds* work that is
ready rather than blocking, gaps on the pacer's own clock are uneven
(`CV > 0.2`, `max/min >= 2`), no gap comes faster than `gap_floor_s`, and a round
costs bounded wall-clock time. The split is not a softening: in production the
pacer's clock *is* the wall clock, so asserting the planned gaps asserts what the
deployment does, while the wall-clock estimate was always an artifact of how fast
the test harness happened to poll.

Per-action-kind caps now sit beside the single daily cap: `[limits.send_caps]`
states `kind = n` (the kinds belong to the bound pack — `comment` here, `push`
and `mail` on PTT — and the core has no vocabulary of its own), and a `total`
key inside it is the platform-wide day, which outranks `daily_comment_cap` as
the number that stops a send. A cap that stops an action **names itself**: a
queue row and an audit line that just say "blocked" are a mystery to whoever
is watching, so the runner writes which cap closed — `kind cap for 'push'
(20/day)` and `daily total (30/day) reached` are two different instructions —
and `status` reports per kind both `left` (what would actually go out, i.e. the
smaller of the kind's headroom and the day) and `own_left` (the kind's own
space). One number alone would either promise a send that never happens or
blame the wrong thing.

`[limits] out_of_window_action` says what "outside the window" means, because
two platforms mean two different things by it: `wait` postpones to the next
opening without burning a send attempt (fb2's rule — the Friday draft must
survive the weekend rest, and a round that blocks for six hours never returns),
while `require_human` hands the decision to a person (PTT quiet hours — a push
cannot be edited or taken back, so "it is late" is a reason to ask, not a
reason to promise a send at 09:00). `status.pacer.out_of_window_action` prints
which mode is in force. A registry `choices` list is now **enforced, not
displayed**: `config set` refuses an unlisted value and `doctor` flags one
already written down, because a knob that accepts junk is a round that dies
later at window construction.

Every day boundary and every wall-clock hour is computed in `[tz]`, never in
the machine's zone: `active_hours`, the `hourly_soft_cap`/`daily_comment_cap`
windows, the read budget's day and its stop-flag reset, and `[digest] hour`
plus its once-per-day key. That is a deployment requirement, not a nicety: the
box moves (see `docs/deploy.md`) and cloud boxes run UTC, so caps rolling on
the host clock while the send window rolls on `[tz]` splits one operator day
across two counter-days — the allowance refills mid-window, the digest fires
five hours early, and `status` counts a day the pacer is not spending.

Three rules that keep the tempo from becoming its own tell: the wake-up
when the active window opens is scattered over the first half hour
(`10:00:01` every single day was a clock pattern of its own), the patrol
walks the scope in a **shuffled** order (a fixed first container reads as
a scheduler fingerprint), and **waiting is not a failure** — being
deferred by the window, the budget or a `Blocked` cooldown does not
consume a retry attempt. That last one matters more than it looks: with
`[work] max_send_attempts = 2`, an implementation that counted deferrals
used to delete a draft queued on Friday because the weekend rest closed
the window twice.

`--no-send` is a real dry run: patrol, judge, gate, queue and pace exactly as
usual, but the executor records `no-send(...)` instead of clicking.

## 8. Scope

The guard is enforced twice: at enqueue (a draft for an out-of-scope container
never enters the queue) and again before the click (a container paused or
removed in the meantime stops the queued action as `needs_human`). Refusal is
rc 2, and the object is neither queued nor dropped — it waits for an operator.
Patrolling replies/mentions is *not* container-filtered (someone can mention you
anywhere); only sending is guarded.

The key vocabulary is the pack's (§5), and so is the container `kind` that
`scope add` files alongside it: `groups/…` is a "group" in Facebook's grammar,
`board/…` is a "board" in PTT's, and the work order carries that word to the
agent as `container_kind` without the core ever interpreting it. Two answers the
engine used to guess — "may this key be scoped at all?" and "what kind is it?" —
are now the pack's, because both have consequences an operator has to be told
about: storing a site *section* (`other/feed`, the bare `home`) looks like
permission and behaves like nothing, and a container filed under the wrong kind
offers the order the wrong write path.

Selecting the platform is itself a **guarded** knob (`[platform] id`, covered by
the consent hash): one identity = one login = one queue = one platform. Switching
it translates nothing that is already stored, so `doctor` warns when none of your
scope containers is somewhere the newly selected pack can scope (the advice is
two platforms in two state directories, not one queue with two vocabularies), and
the change re-asks consent — "which site am I on" changes what a send *means*,
not merely how fast it goes. `status.platform` prints the id, its source
(`config` / `default` / `$SOC_PLATFORM`) and the alternatives; `config set
platform.id <typo>` is refused with the list instead of falling back, and a pack
that cannot load fails as one usable line rather than a traceback, with
`Writers` carrying it as `needs_human` so `status` — the screen you read to find
out why nothing moved — survives to say so.

## 9. Approvals and notifications are data

A held draft is a row, not a chat message. `fb2 pending` lists what waits;
`ok`/`no` act on it whenever a human decides, hours later if needed. `pending` is
everything awaiting a human, not merely rows with `status="pending"`: pipeline
refusals, send-layer refusals and platform blocks are all listed (with `blocked`,
`block_atoms`, `block_fix`), each row saying which verb answers it and how. A system
that promises never to discard an answer can still lose one by not listing it — which
is why ④ changed the listing rather than adding a new state.

Notifications live in `state/fb2.db` until `ack`: an agent that goes offline
misses nothing, and ≥`[notify] merge_after` pending items collapse into one
line so a backlog arrives as a summary, not a wall. Delivery channel is the
agent's business — the core ships `json` and `stdout` notifiers only. Three kinds
of refusal keep their own name in that table, because they mean different things to
whoever reads the digest: `pipeline` (our own pipeline said no), `pending` (the gate
is nervous), `platform_block` (the site will not take this text as written).

Rejecting (`fb2 no <id> --reason ...`) marks the event `skipped`, writes the audit
row, and **reopens the writer job that made the text** (`gen`, `status=open`) rather
than stacking a second order. From ④ the reopened order carries the measurement, not
just a hint: the operator's reason and the platform's fix (which rule, which number,
how much to cut) go into `work_orders.style_hint` **and** into the payload's
`rewrite_hint`, which is the text an agent reads from `tasks --json`. `fb2 no
--reason` is worth typing precisely because a reopened job that only says "write it
differently" sends the writer back to guessing — and guessing is how a 42-byte limit
ended up being self-reported as 大致符合.

## 10. Observation replaces the dashboards

`status --json` is the surface (bindings, budgets, queue counts, holds,
provider health, gaps CV, config problems, the platform pack in force, the
`output` block ⑤ added — which voice is answering, who chose it, what the pack
would have chosen, what was refused, and the rc mapping in force — and a
`gate` snapshot: which tiers exist and what each one means, which atoms are in
force and which of them can answer `block`, what text limits the active platform
declared, which core holds the operator switched off, and any atom problem found
in the rules). `trace e123|d123|a123` answers
"who decided that, and why" by joining event → orders → draft → action →
notifications plus the tail of `state/work.jsonl` and `state/audit.jsonl` — a
platform block is visible there as `draft_blocked` with the atoms that spoke.
`risk --json` lists findings without acting. `digest` is today's summary.
A dashboard is just a renderer of `status`; it does not get its own loop.

`doctor` runs 25 checks on a Facebook deployment and 24 on a PTT one, five of them new
since the split. The difference is not a config accident: a check row can now come from
the pack (M2), and the `browser selectors` row is Facebook's to ask - a PTT deployment
used to be shown that row and told its Playwright selectors were fine, which is a green
light about a machine that has no browser in it. The two newest answer about
the machine rather than the deployment - the shared record, and `$SOC_SOFT_CAP` - and
both report what `ledger.describe` / `ledger.soft_state` already decided rather than
re-deciding it here, including the two laws the record already keeps: absent and
unreadable are different sentences, and staleness is a note rather than a problem (so
`doctor` and `soc ledger` give the same rc answer about the same row). The other three:
`platform pack` (which
pack is in force, who chose it, the container-law result, what it could switch to,
whether existing scope rows still mean what that pack thinks, and the dials that
pack owns in its own section — §5), `output
voice` (§3: which accent answers, who chose it, what the pack would have chosen, the
mapping in force, and warnings for a refused written value and for a platform whose
pack never declared an accent at all), and `gate atoms` (§6). The `gate atoms` line
states its four facts plainly: which atoms
are in force, which can answer `block`, what text limits the platform declared, and
which core holds are switched off. A pack that declares neither `text_limits()` nor
`gate_atoms()` is named, with the consequence spelled out — a refusal that arrives
late costs a send attempt and a risk mark instead of stopping the text.

## 11. Selectors and drift

Default selectors ship inside the provider (`selectors_default.py`, versioned
with the code), and `config/selectors.toml` is the only override file.
`fb2 doctor` compares the two and reports unknown override keys as typos, so a
DOM change is found by measurement (`fb2 x-probe <url>`, `doctor --online`)
rather than by a human editing a CSS string at 2am and hoping.

Facebook's own walls are detected in one place: `actions/base.navigate()`,
which every read and every write passes through, calls
`driver/session.guard_page()`. A **security checkpoint** becomes an
identity-level 24 h cooldown (`Blocked`), because the session is being
questioned, not this one action: the queued object goes back to waiting
and retries by itself after `fb2 resume` instead of being dropped. A
**temporary block banner** is the same shape with a shorter wait. A
**login wall** is `NeedsHuman`, because waiting does not fix a
logged-out profile — a human has to run `fb2 login`.

The **reason** is stored with the cooldown
(`fb2/shared/queue/store.py:cooldown_reason`) and reaches
`status`/`risk`/`digest`. That is the only way a block banner and a
checkpoint read as the two different instructions they are; without it
every cooldown looks like "you sent too fast".

## 12. Deployment invariants

No absolute paths in code or config: the repo locates itself, and
`FB2_HOME`/`--config`/`--state`/`--data` override. Fresh install = `fb2 init`;
there is no migration from the old `army.db` on purpose — state that has to be
converted is state that gets silently mangled. `state/` is disposable: copy the
directory to move the whole deployment, delete it to start over. `$SOC_LEDGER` moves the one record that sits ABOVE the deployments (`~/.soc/ledger.db` by default): which deployment folders this machine has run, and the settings hash each agreed to. It is not part of a deployment — copying `state/` does not move it, deleting it costs nothing but the shared view, and it never holds spend.
`$SOC_SOFT_CAP` is the other machine-level number, and it is an environment variable rather than a `[limits]` key for the same reason the ledger path is: it describes the machine, not a deployment. A machine-level fact written into N deployment configs is N sources for one number, which is the shape of bug this project has been bitten by twice (the read/write bind vocabulary, and the shared day total) — deployments whose caps disagreed would each enforce a different total while each believed it was enforcing the shared one. Three shapes, and only two of them are answers: absent or empty means no shared cap, which is what shipped until an operator asked for one; `0` is a real cap and not a switch, meaning nothing may be sent without a person; a value that is not a whole number (or is negative) is neither "off" nor "zero" but unknown, which parks unapproved sends and names the value that made the total unjudgeable. The number counts sends across every deployment on this machine; each deployment's own hard caps still apply on top of it, untouched.
`fb2 doctor` is offline by default (`--online` is the only thing that starts
Chromium). One identity per deployment; two accounts mean two `FB2_HOME`s, not
two rows in one queue.

## 13. What `tests/` guards (the acceptance list, as behaviour)

1. A fresh deployment passes `fb2 doctor` offline, with no absolute paths stored.
2. Copying `state/` to another directory yields the same `status` — the
   deployment is a folder, not a machine.
3. `step` → `answer triage` → `answer gen` → gate `tier` → queue → fake send →
   `sent`; `trace` links event → draft → action and quotes the work-log lines.
4. The gate holds what must stay human: long draft, sensitive word, first-seen
   author, confirmed notable, high-risk container; `ok --edit` changes the text.
5. Refusals escalate the ladder (`我是 AI` → different instruction) rather than
   resending the same sentence.
6. ≥20 sends in one process, all text unique, and rounds *return* instead of
   sleeping (deferral, not blocking): the loop advances the pacer's own clock
   from the previous round's `drain.pace_until`, asserts the queue held
   ready-to-leave work for ≥15 of those rounds, that gaps on that clock are
   uneven (`CV > 0.2`, `max/min ≥ 2`, ≥3 distinct values) and never faster than
   `gap_floor_s`, and that a round costs bounded wall-clock time
   (`per_round ≤ 0.45 × median`). `gap_audit_cv` is still measured, printed and
   quoted in every failure message, but no longer asserted there — at n≈19 it
   was a coin flip, and the harness clock now spaces that stream. The
   statistical claim moved to `tests/test_pacing_distribution.py` (20 000 draws
   of the same sampler, `CV > 0.5` against the theoretical 0.795, floor and
   same-seed reproducibility included), and the window rule of §7 (the minute
   you wrote is inside) is asserted at :00/:30/:59 in `tests/test_pacing_layers.py`.
7. Read budget exhaustion stops reads and exits rc 5; sends are unaffected.
8. `watch` holds the lock: a concurrent `step` refuses with rc 1.
9. An out-of-scope container is refused at enqueue and again before the click
   (rc 2; the object is neither queued nor dropped). A `scope off` mid-flight
   turns the queued action into `needs_human`.
10. Providers are interchangeable: the same fixture reality through `fake` and
    `file_import` produces the same events; a purpose bound to a provider that
    cannot serve it is a `doctor` failure, and `answer` on a closed order is
    idempotent.

11. Tempo is not a signature of its own: patrol order varies between
   rounds, the first wake-up of the day is scattered, and deferring
   costs an action nothing (tests/test_wiring.py).

12. Consent: with no record the deployment rehearses and clicks nothing; one
    grant releases the same pipeline; a guarded change (`40 -> 400`) puts it
    back on hold until the difference has been shown and accepted; a knob that
    cannot change what gets sent never holds a send; `revoke` stops sending
    again with a note, and the ledger records every one of those transitions
    (tests/test_consent.py).
13. `fb2 onboard` applies the collected answers in one idempotent call, keeps
    the rehearsal switch separate from the agreement, and ends by reporting
    what is still waiting instead of leaving the agent to invent the question
    (tests/test_consent.py).
14. The cold verbs answer what a dashboard used to draw: `find` announces a
    filter it could not apply instead of quietly ignoring it, and points at a
    command that works; `log` reads the streams as data, oldest first, keeping
    a line it cannot parse; `db` sizes the file, prunes the payload while
    keeping the thread traceable, refuses to write through the SQL door, and
    writes a backup that opens; `config` catches an invented key and a wrong
    type, honours the local layer in the next round, never rewrites the
    commented file, and admits which knobs are not wired; `notable`
    export/import round-trips the evidence and refuses an invented status,
    while `suggest` counts without deciding (tests/test_ops.py).

15. The layers that used to leak into each other: a cap can belong to one action
    kind while the platform's day is still the thing that stops it, and the number
    shown distinguishes the two (`left` vs `own_left`); a quiet window may wrap past
    midnight and the operator chooses whether that holds work to the morning or hands
    it to a human; the container grammar is answered by the pack, so one target keeps
    its identity under one pack and splits in two under another, and a pack that
    cannot answer the container questions is refused at load rather than halfway
    through a send; the gate has three answers and only a pack can give the third,
    a `block` costs no send attempt, a rule cannot cancel the site, an approval is
    asked again of the text that is about to leave, everything awaiting a human is
    listed by `pending`, a rejection carries the measurement back to the writer, and
    a check that cannot run is a hold and never a green light
    (tests/test_pacing_layers.py, tests/test_platform_packs.py,
    tests/test_gate_block.py).
| 16. | **⑤ one result language, three accents** | a closed reason vocabulary picks
    the core rc and a call site cannot overrule it; one table maps that rc to each
    voice's number, and a missing row, a missing voice or a hole inside a row raises
    instead of answering 0; the accent comes from the platform pack and can be
    overruled by flag, environment, config file or console script in that order, with
    `status` printing which layer spoke; the three installed names each exit their own
    number for a bad verb (`fb2` 1, `ptt` 4, `soc` 4) with no traceback, each prints
    the name somebody typed in its usage line rather than `fb2`'s, and each `--json`
    failure envelope is parseable while fb2 keeps stdout empty; the manifest's
    `[project.scripts]` stanza and the wrappers' docstrings are checked against each
    other so a command cannot be declared without a voice or wired to the wrong one, a `--dialect` typo is refused outright while a
    typo written in config.toml falls back and reports itself everywhere; the printed
    envelope and the process exit are one decision, and a failed verdict still carries
    its `data` so a caller that changes voice never gets fewer facts; every documented
    knob resolves through `find_path`, `allowed`, `config explain` and `config show`
    (the last two could not see `[platform]` or `[output]` until this was derived from
    the registry); a pack that invents an accent is refused when it loads; the read
    budget answer is 5 in fb2's voice, 3's `next_action` in PTT's with rc 1, and 5
    unmapped in the neutral one; a bad verb or flag exits 1 for fb2 and 4 for PTT
    instead of leaking argparse's 2, while `-h` still exits 0; and `docs/PROTOCOL.md`
    §3's numbers are compared against `dialect.TABLE` rather than trusted
    (tests/test_core_result.py).
| 17. | **⑥ a platform's own dials, one registry** | a pack the core has never
    met contributes `[novel] min_push_gap_s`, and `find_path`, `allowed`,
    `describe`, the default and the value all answer for it; the pack's section
    must be its own id, its own default must satisfy its own type, and a reader
    string outside its own tree is refused when it loads; the shipped `fake`
    pack's two dials show up in `status.platform.knobs`, `config show`,
    `explain` (with whose dial this is, and whether this deployment is on that
    platform) and `doctor`; a guarded one produces the same consent diff
    (`30 -> 45`), the same dry-run brake and the same release as a core knob,
    while an unguarded one stays out of the consent snapshot; a written
    `min_push_gap_s = "thirty"` is named in `config_problems` and the pack falls
    back to 30 rather than handing an unusable value to the platform; `[novel]`
    under another platform is reported as valid settings that do nothing here
    rather than as a top-level typo; an ability written beside the manifest
    rather than on it raises at load — the check that found ④'s text limits
    sitting unread in both built-in packs, with every test green because each
    one registered its own fixture pack; and no core source file names a
    pack-contributed key, with the allowlist deliberately empty and a row that
    stops matching failing on purpose (tests/test_pack_knobs.py).
| 18. | **M1-a a platform the core has never met** | the shipped `ptt` pack
    registers through the same spec string its entry point uses, and every door
    the core owns — the container law, `config explain`/`set`/`show`, type
    validation, the consent baseline and its re-grant, `doctor`'s `gate atoms`
    row, `status`, the top-level-key question, the gate's three tiers — answers
    for PTT's board names, Big5-byte limits, push interval and pacing classes
    while no core file names a PTT **dial, board name or byte rule** (measured:
    57 mentions of the string `ptt` do live in `soc/core/`, and they name the
    *voice* — `--dialect ptt`, the prog name, ⑤'s rc column — which is a
    different thing from platform physics, and is the one place a platform's
    name is allowed to reach the core; a test enforces the narrow version, on
    *executed* literals, so docstrings are not what keeps it honest); a
    board's required prefix can
    only ever `hold`, because reading its categories needs a login
    (`post_kind_list`) this box does not have, and an unread rule is a hold and
    never a pass. What this does **not** yet prove: PTT writers, publishing and
    verbs (its readers arrived with M1-b — see rows 19-20); the core consuming
    `pace_class`; the `[ptt]` numbers
    being obeyed at send time; `[ptt] send_caps` outranking the core's own
    `[limits] send_caps`; and any live write at all, 2FA included
    (`docs/DEFERRED-NEXT-ROUND.md` D1/D7). The four ways these checks stayed
    green while being wrong are fixed at the layer that lied, not in the prose:
    `_title_of()` fed a *string* into a dict-only loop, so both title atoms
    answered "no title" forever and an atom with no opinion looked exactly like
    an atom that passed; `config explain` assertions grepped prose while the
    printer says `needs your agreement` yes or no for every knob, so a substring
    test fails on a correct answer (guardedness is read from the payload, as ④
    and ⑥ do it); a consent red blamed the core for a check that never created
    a baseline plus a `conftest.setup()` that read fb2's `["hash"]` path, so a
    PTT-voice deployment could not be onboarded at all (fixed with a `payload()`
    door that unwraps only a real envelope, and a re-grant, because without a
    release step nothing can tell "released" from "stuck in dry-run forever");
    and a grep of `doctor` for a sentence no doctor check prints now asserts the
    `gate atoms` row that really does list the pack's atoms and byte limits
    (tests/test_ptt_pack.py, `docs/PTT-API.md` — the inventory of what the
    installed PyPtt can and cannot do for the writers still to come).
| 19. | **M1-b ingest: a board becomes events** | `ptt_file` turns 10 fixture
    rows in PyPtt's own shapes into events filed under `board/gossiping`; a
    re-patrol adds nothing; a push row with no board is *named* through
    `health()` instead of being filed under whichever board happened to be next
    in line, and the round still returns rc 0 — a read failure never breaks the
    round; an article id never becomes a container; and the epoch inside
    `M.<unix>.<hex>` is what dates a push, because a clock label like "10:31"
    has no date at all. `ptt` reads the same shapes live through PyPtt —
    imported inside the call, never at module import, so a box without the
    optional extra still runs every other platform and hears the install
    command instead of an ImportError — and its failures arrive in words the
    core already owns (`rate_limited`, `network`, `needs_credentials`,
    `needs_human`, `out_of_scope`, `precondition` from `result.REASONS`), with
    `time.sleep` measured as never called and `builtins.input` rigged to
    explode: "does not sleep inside a read" and "does not prompt" are
    measurements here, not intentions, and `WrongIDorPassword` is
    `needs_credentials` rather than `rate_limited`, because an agent told to
    retry later will hammer the login endpoint until PTT answers
    `LoginTooOften`, which then reads like a different problem. Both readers
    route through one mapper (`providers/rows.py`), checked with a spy and each
    reader called separately, so a private copy would show up as an empty list
    rather than as a sentence in a docstring — `file_import` lost 66 duplicated
    lines and its 11 checks stayed green across the move, which is the evidence
    the move changed nothing, not a claim. What this does **not** yet prove:
    publishing was unbuilt then (M1-c has since built a push-path
    writer — see row 20); a reader named `ptt` is still not one,
    the comment pass that would turn pushes into events during a patrol is the
    patrol's own promise and nothing here tests that the scout asks for it
    (`read_comments` is tested at both providers; `scout._patrol_container`
    never passes a cursor either, so paging is proven at the provider seam and
    nowhere else); the core consuming `pace_class` or obeying the `[ptt]`
    numbers at send time; and any live network read — `health()` says in as many
    words that it did not attempt one, so a green `ok` there must never be read
    as "PTT is reachable". Live write and 2FA stay deferred
    (`docs/DEFERRED-NEXT-ROUND.md` D7). 12 checks in `tests/test_ptt_live.py`
    plus the 11 in `tests/test_ptt_ingest.py` bring the suite from 142 to 165.
| 20. | **M1-c publishing: a send that cannot be confirmed is a human's job** |
    The push path: `push`/`boo`/`arrow`/`comment` are all PyPtt's single push
    primitive (`comment(board, CommentType, content, aid, index)`), and after it
    returns, `providers/publish.py` re-reads the article (`get_post`) before it
    claims anything. `SendResult.status` has two values, and `writers.py:211`
    turns `unverified` into needs_human with a warning against blind retry —
    a branch that has existed since the fb2 port and that **no provider in this
    distribution had ever taken**, because fb2's writers always answered "ok".
    The answer here is three-way — landed / cannot tell / not there — and
    "cannot tell" is its own answer, never a synonym for the other two, because
    the accident this tool was rebuilt from (2026-07, the frozen ptt-skill
    incident log) was a comment that had in fact landed, was reported as a
    failure, and was sent a second time. A failed read-back is deliberately NOT
    raised as an exception: the write already happened, and an exception would
    let the queue put the same line on the wire twice. First `[ptt]`-declared
    behavior the core obeys: read-back defaults on, and the switch is `ctx.opts`,
    not `[ptt]`, because `Ctx` is handed to providers *instead of* the Config
    object ("they must not reach into app config", providers/base.py:61); the
    provider default equals the pack's declared default and a test reads the
    pack's own table so the knob and the writer cannot drift while both print a
    green tick. Kinds M1-c did not wire (reply/post/mail/delete/money) answer
    `precondition:` and say they were NOT sent — `post` needs the board's title
    index behind a logged-in post_kind_list, and inventing it would produce a
    write nobody agreed to. The check that found the deployment also found a
    core law: `config.py` validated `[write]` keys against a fixed list that is
    Facebook's write vocabulary, so `[write] push = "ptt"` was refused *during
    config load* — publishing on PTT was impossible by law rather than by
    omission, and the only sound of it was a ValueError nobody would have read
    as a deployment problem. That is the fifth place platform physics sat in the
    core after ③'s containers, ④'s hard rules, ⑥'s dials and `KINDS_WRITE`; the
    names a platform may bind now come from that platform's `bind_names`.
    Facebook declares the old list verbatim, so no fb2 deployment gains or loses
    a binding because the list changed address, and a check asserts the declared
    set still equals what the core used to ship; an unknown `[platform] id`
    contributes nothing, so the law stops being one platform's vocabulary
    without becoming permission. Also de-Facebooked: the core's unverified
    message said "not verifiable in the DOM — look at the profile", which was
    one platform speaking through every platform's answer — on a PTT send it
    would have sent a human to a Facebook profile instead of the article. The
    rule stays the core's; where to look is the provider's sentence, carried in
    `note`. Verified rather than assumed: no fb2 writer ever produced
    `unverified` (browser and api always answer "ok"), so nothing loses a hint
    by moving that sentence down a layer. Two test-hygiene findings, both real:
    a file-scope import of another test module pulled PyPtt into the process and
    broke `test_ptt_ingest.py`'s "this path never imports PyPtt" (green in the
    whole-suite order, red in a five-file subset — green by luck of ordering is
    not green), and the assertion it broke was itself process-wide
    (`"PyPtt" not in sys.modules`), a fact about test order rather than about
    the code under test; it now measures `sys.modules` growth around the patrol,
    which is narrower and stronger. Related and recorded rather than fixed,
    because the repair ripples: two pack test files define a fixture named
    `ptt_pack` that answer to different types, and one registers a synthetic pack
    under the real id with `replace=True`, hiding the shipped pack from anything
    that asks afterwards. What this does **not** prove: a whole CLI round for a
    PTT deployment — `Writers` is built directly, which bypasses consent on
    purpose, since consent belongs to the round (`step` ORs it into `no_send`,
    step.py:56-60) and a bypassed consent must never be mistaken for a
    deployment that has one; no shipped config binds a PTT writer yet. Any live
    write and 2FA (D7), and the core consuming `pace_class`, the `[ptt]` gaps and
    `[ptt] send_caps` over `[limits] send_caps` — the last three remain declared,
    not obeyed, and §5 now says exactly that. Measured: 165 → 178 → 180 passed /
    0 failed / 0 skipped in three identical full runs; 59 checks green across the
    five PTT and pack files in any combination and order; deployment untouched
    (23 checks, the same five not-ok rows, 0 bytes on stderr); no added line over
    88 characters, counted with python `len()` rather than byte-based `awk`. 本刀另出貨 `config/ptt.example.toml`：讀取綁定刻意用**離線檔讀器**，所以一個新副本不必先拿到帳號就能把骨架跑起來。寫這份範例抓出我自己三個錯，全部釘在 `tests/test_ptt_deployment.py`：(1) 一個不存在的 `[persona]` 表 —— 真相是 `[[account]]` 列，加一個**裸的頂層鍵** `identity`；(2) 憑證寫在 `[ptt]` —— provider 只讀 `ctx.opts`、從不讀 `[ptt]`，正確的家是 `[providers.<name>]` 的 `secret_env`，值是**環境變數的名字**、永不進檔案（我上一版寫「PTT 憑證只能寫在 pack 表、沒有環境變數捷徑」，方向正好相反，在此收回）；(3) 一個核心根本沒有的 `[scout] post_kind_list`（`ScoutCfg` 沒有它、不在 `[scout]` 允許清單、也沒有任何讀器消費它），而文件本來就寫對了：它是要登入才從 `get_board_info` 讀得到的看板事實 —— 錯的是我帶過來的筆記、不是文件（記憶不等於樹，本專案第三次）。

順帶修掉本節上一版的錯誤宣稱：載入器**不會**拒絕未知的 pack 鍵，它把整張 `[ptt]` 原樣收進 raw，只有勸告層 `cfg.problems()` 把它列成 unknown key —— 換言之放錯地方的設定會**靜靜躺在檔案裡、誰也不讀**（看起來像設定、行為像沒發生，與 `post_kind_list` 同一種危險）。範例現在只放 pack 已驗證表裡的鍵，而且每個開關的值都必須等於 pack 宣告的預設（測試逐個比對，免得範例不自覺把閘門放弱、或替操作者動了節奏數字）。另外記一個真實陷阱：讀者與寫入者共用一張以 provider 名字為鍵的 opts 表，所以只有寫入者收的鍵（`require_read_back`）若寫進 `[providers.ptt]`，一旦同名也被綁為讀者就會被讀器拒絕 —— 範例因此把開關留在 `[ptt]`，共用表裡只放兩者都收的 `secret_env`。

上一版記下的**法律缺口已修** ✓：勸告層（`knobs.py`）過去用 fb2 的舊詞彙驗 `[read]/[write]` 鍵，於是把 `push/boo/arrow` 說成 unknown，儘管載入層（`config.py`）早在 M1-c 就接受它們 —— **兩處各自留一份詞彙正是它們漂移的原因** ✓,現在 pack 那半的名字由 `packs.bind_names` 一处計算 ✓、兩層共用 ✓(各層自己的核心名字留在原地 ✓ 因為會隨平台改變的就是 pack 那半 ✓ 所以它絕不能複製 ✓)。範例的檢查也從「只能剩這一條 ghost」改成**對空集合的等式** ✓：上一版特意寫成等式而不是放行清單 ✓,所以在缺口修掉的那一天它如約轉紅 ✓、逼我把例外删掉 —— 這段就是那一天的記錄 ✓。範例現在剩的 3 條 problem 全是 `ptt`/`ptt_file` 未註冊的產物 ✓(這份 checkout 的 egg-info 是旧的 ✓ 已記病灶 ✓),不是範例自己的毛病 ✓;出貨的 facebook 配置仍然是 `problems = 0` ✓,合併词彙沒有弄壞它 ✓(facebook 的 union 等於原来的集合 ✓ 已有守檔 ✓)

不證明：實機寫入（D7）、以及一整輪跑過 —— 剛實測 `step` 在這份範例上報 `scout.skipped = outside [scout] active_hours`、且 `persona: no active persona`（persona 是狀態側預設集，要 `persona use <preset>`，不是配置），所以整輪那一刀得先處理的兩件事裡 ✓,第一件對一個 **PTT 形状的合成部署**已經做了 ✓(`tests/test_ptt_round.py` ✓ M1-d A2-c ✓):巡邏真的讀到列 ✓(`events_new >= 1` ✓)、開出訂單 ✓(`orders_opened >= 1` ✓)、`skipped` 為空 ✓,而且在 `--no-send` 下 `sync.sent = 0` ✓ —— 這一條**不是**發送證據 ✓:測試還特意把寫入綁定钉成 `push = "fake"` ✓ 並斷言沒送過 ✓,免得一條綠的整輪測試被讀成「實機寫過了 ✓」。第二件(persona ✓)仍是狀態側的事 ✓(`persona use <preset>` ✓),配置給不了聲音。**出貨那份範例仍未被驅動過整輪** ✓:它的 `active_hours` 走預設 08:00-23:00 ✓、而視窗在凍結清單上 ✓,所以我不是讓測試變綠而去動它 —— 這是**刻意留下的差別 ✓ 不是漏掉** ✓;要在真範例上跑整輪 ✓,得由操作者自己選時段 ✓ 並先 `persona use` ✓

21. **M1-d（2026-07-30）：PTT 部署成為一份可複製的檔案、一輪真的透過命令列巡邏、平台自己的數字開始被唸。** 五件事，各自有各自的檢查，不互相借證：(一) `config/ptt.example.toml` 出貨，讀取綁定用離線檔讀器，所以新副本不必先有帳號就能跑骨架；它自己的三個死鍵（`[persona]` 表、寫在 `[ptt]` 的憑證、`[scout] post_kind_list`）全被載入器或勸告層抓出，三個都在 `tests/test_ptt_deployment.py` 钉成檢查，其中憑證那一處我上一版寫反了方向（provider 只讀 `ctx.opts`，正確的家是 `secret_env`，值是環境變數的**名字**、永不進檔案）。(二) 一整輪 PTT 巡邏經真的 CLI 跑通（`tests/test_ptt_round.py`：`events_new >= 1`、`orders_opened >= 1`、`skipped` 空、`--no-send` 下 `sync.sent = 0`），且寫入綁定被刻意钉成 `push = "fake"`，免得一條綠的整輪測試被讀成實機寫過。(三) 勸告層不再只說 Facebook 話：`knobs.py` 的 `[read]/[write]` 詞彙現在與 `packs.bind_names` 共用同一個答案，PTT 範例的 ghost 歸零，出貨的 facebook 配置仍 `problems = 0`。(四) 每日上限成為一個數：`merge_caps` 在操作者的 `[limits.send_caps]` 與 pack 的 `send_caps` 之間取**較紧者**，並記住贏的是誰（`snapshot()["cap_origins"]`），facebook 因其 pack 不宣告任何鑰而完全不變（有檢查钉住這件事）。(五) 間隔底與 `immediate` 進了時鐘：`packs.pace_classes()` 是與 `knob_table` 同形的解析門，`Pacer.pace_floor(kind)` 每個 `Pacer` 對象一次、而不是每個動作一次，決定抽成純函式 `next_pace_time`（底只抬高等待、`immediate` 丢掉對數取樣但保留底）。

它沒有證明的，寫在檔案裡而不是靠讀者推：實機寫入（D7，帳號與同 IP 手動 2FA）；「兩次發送真的等了那個底」端到端經佇列驗證已由 `tests/test_ptt_pacing.py` 最後一條補上（同一把釘住的時鐘同時交給 pacer 與佇列：底未達時 `run_once()` 回 `False`、等待不燒嘗試次數、時鐘推過去後第二件真的送出）；出貨那份範例仍未被驅動過整輪（`active_hours` 在凍結清單上，我不為測試綠去動窗口）；`reply/post/mail/delete/money` 五個 kind 仍未接，綁了會得到 `precondition:` 並明說沒送出。

22. **M3-a（2026-07-30）：一台機器知道自己跑過幾個部署，而且共享帳本拒絕當花費的第二個來源。** `soc/core/ledger.py` 是第一個站在此之上的東西：`$SOC_LEDGER` → `~/.soc/ledger.db`，定位只有兩步(每一步都是操作者會猜錯的地方，所以不多给第三步 ✓)，而且**永不進 `state/<platform>/`** ✓——那個資料夹是一個平台自己的(它的 db、佇列、log、鎖都在那裡 ✓)，`paths.platform_state()` 的 docstring 從排版那天就寫著「共享的跨平台真相是 M3 ✓」,所以這一刀是在還代碼早就許過的願 ✓。登记发生在**建造 `App` 的那一處 ✓**、不是在 `init`：两個理由都是接线時才看見的 ✓,一是比自己更早建好的部署仍会被看見 ✓(否则它们永远隐形 ✓),二是 `last_seen_at` 从此真的回答「上次被用是何時 ✓」而不只是「当初有没有耐心跑过 init ✓」。它存三件事：身份(以放配置的資料夹为 key ✓ 身份名会撞 ✓ 資料夹不会 ✓)、每個部署最後同意的 settings hash ✓、以及最後被用的時間 ✓。

它**不复制花费** ✓：共享的當日總量是从各部署自己的 `spends` 读出来的 ✓ 并且用与 `Budget` 完全相同的 `identity AND day` 形状 ✓。早一版我数的是整颗数据库 ✓,于是当同一个档案里还有第二个身份時 ✓ 共享视野与部署自家的額度就对不上 ✓——这是这个模块存在的理由本身 ✓、由跑出来抓到 ✓ 不是推理出来的 ✓,现在被检查钉住 ✓(测试插入一笔没人登记过的身份 ✓ 并要求它不被算进来 ✓)。三種同意状态分开 ✓：从未记录(`None` ✓)、同意过某个 hash ✓、以及撤销后的「没有同意 ✓(`""` ✓)——撤销若留着旧 hash ✓ 就是在告诉别的视野「这个部署还可以发送 ✓」,而那正是撤销要拦住的事 ✓。**读不到是一个说法 ✓、绝不是零 ✓**(零与「今天什么都没花 ✓」无法分辨 ✓ 而低估花费就是软上限开始说谎 ✓);**写不进去时部署照常工作 ✓**、并把原因说出口 ✓(探针当场给出 `FileExistsError ✓` 原文 ✓)——这就是它与 `consent._append_ledger` 那种静默 best-effort 的分界 ✓：别人会读这个档案 ✓,共享的東西悄悄地坏掉就是把「四个部署 ✓」变成「一个部署 ✓」的那条路 ✓。分层也被钉住了 ✓：`observe.status` 只报档案本体说了什么 ✓(它手上没有 App ✓)、registration 的理由由 `cmd_status` 并进来 ✓；我第一版测试 assert `view["registration"]` 拿到 `KeyError ✓`——那是我把两层混了 ✓ 不是两边的错 ✓,于是干脆把「这一层没有那个键 ✓」写成一条检查 ✓。读共享视图永不建档 ✓(观察就只是观察 ✓)。

**尚未做、且不假装 ✓**：`soc status-all ✓`/`digest`/`ack`/`consent`/`ledger` 这几个跨平台动词(M3-b ✓ 建立在本刀之上 ✓)；跨部署當日软上限的**执行** ✓(`approval_exempt` 我查过 ✓ 全树不存在 ✓ 所以不能假设它有用 ✓)；`doctor` 还没把共享帳本列成一项检查 ✓(目前只有 `status` 会说 ✓)；以及 `spend` 總量目前只是「读得到 ✓」的跨部署视野 ✓ 还没接到任何发送前的判断里 ✓。實機驗證仍受 D7 ✓(账号与同 IP 手動 2FA ✓)阻挡 ✓ 本刀没有任何一条声称看见了真实的 PTT 写入 ✓。

兩條我自己犯、被測試當場抓住的法律錯誤也留在這裡：`knob_values` 放進 `Pacer.__init__` 讓 pacer 變成**第二個評平台拼錯的地方**（三條檢查紅，各自要的是既存那一条诊断），修法是不認識的平台在這裡不貢獻任何東西、判斷留給本來就在說的那一處——那是我同日在勸告層剛拆過的同款病，我自己又長回來一次；以及我在 `merge_caps` 的規則段落裡寫了「PTT」，被「核心要盲 ✓那條 grep 檢查正點抓紅（法規是對的，我是錯的）。另有三個探针本身的錯：守門量了 over88 卻沒放進條件、探针拿 `HEAD~1..HEAD` 去量因而把正在修的兩行當成犯行、以及 `print(len(str(n)))` 把計數位數當成計數——一個量了卻不能擋下任何東西的测量，只是給作者看的娛樂，不是守門。

23. **M3-b（2026-07-30）：`soc status-all` 把一台機器的每個部署當面念出來 ✓,而「唸到讀不到」是一個原因 ✓ 不是一個零。** 這個動詞就是 M3-a 那本帳存在的原因 ✓:D3（`docs/DEFERRED-NEXT-ROUND.md` ✓）把它定義成「輪讀輪寫各平台再彙整 ✓」並且明確拒絕第二份待辦資料 ✓,所以它把每個部署自己的資料庫**唯讀** ✓ 什麼都不往上搬 ✓（沒有花費副本 ✓、也沒有待辦鏡像 ✓）。它帶得動的交叉檢查 ✓ 只有這個位置才看得見 ✓:一個部署**自己的** consent記錄 ✓ 與共享索引**記得的**那個 hash ✓ 並排 ✓;兩者不一致它記一筆 note ✓ 不自行裁決 ✓——真正管住發送的是部署自己的那一行 ✓ 彙整沒有權覆寫它 ✓。三件事由檢查釘住而非由我說 ✓:kinds 只照抄不翻譯 ✓（一個 `push` 就算出現在 facebook 部署裡也照樣寫 `push` ✓,讀 kind 字是 pack 的工作 ✓）;`pending_drafts` 用的是 `State.drafts` 同一個謂詞 ✓,所以那個數就是`status` 會列出來的數 ✓ 而不是「等待」的新定義 ✓;每個部署的當日花費走 `Budget` 同一個`identity+day+kind` 形狀 ✓,且 `day_totals` 與 `cross_status` 共用**同一個** `_spend_counts` ✓（三個呼叫端、一個實作 ✓——A2-b 那記 `bind_names` 的教訓 ✓）。三個口音各跑一次 ✓ stdout 只有**一份** JSON ✓:動詞自己印 payload ✓ 而會 wrap 的聲音又印它的 envelope ✓ 就會變成兩份文件 ✓呼叫方的 `json.loads` 當場炸 ✓ 而那正是使用者最先看見的故障 ✓,所以這件事被釘成檢查 ✓。讀不到某個部署 ⇒ rc 1 ✓、理由是 `deployment_broken` ✓、且 `retryable = false` ✓:資料庫不在共享列所說的位置 ✓ 是等不回來的 ✓,改用 `provider_unavailable` 等於答應一個救不了的 backoff ✓。共享帳本本身用不了 ⇒ 一筆 note ✓ 而 rc 仍 0 ✓（不存在 ✓、或存在卻不是資料庫 ✓——兩種形狀都測了 ✓）:共享的東西是禮貌 ✓ 不是依賴 ✓。

它不證明的寫在檔案裡而不靠讀者推 ✓:跨部署軟上限的**執行**仍未做 ✓（`approval_exempt` 依然不存在於這棵樹 ✓）;`ledger` 那個動詞還沒建 ✓;`digest`/`ack`/`consent` 仍是**單一部署**的動詞 ✓（它們本來就在 ✓ 本刀沒有把它們改成跨部署 ✓）;實機 PTT 寫入仍卡在 D7 ✓。還有一處刻意不磨平 ✓:`day` 是機器當地的字串 ✓、住在別個時區的部署有它自己的 today（`Budget` 那個才是它自己的 ✓ 按 identity 算 ✓）——所以跨日的軟上限（D4）到實作時必須先定一個明確約定 ✓,這裡先把話說在樹上 ✓。

兩處缺陷是**檢查抓出來的 ✓ 不是我先想到的 ✓**:其一 ✓ 這個動詞把 App 的 registration note 丟了 ✓（`cmd_status` 從 M3-a 起就在 CLI 層併它 ✓ 而我只讀 library ✓,於是唯一能區分「從未註冊 ✓」與「這個路徑永遠不可能存在 ✓——它的父目錄是一個檔案 ✓」的東西被我丟掉 ✓）;現在它併進 `notes` ✓而不是再開第二個鍵 ✓（一個事實只給一個載體 ✓）。其二 ✓ prose 在共享帳本損壞時會說「nothing registered yet ✓」✓ 那會把人支去重跑一批救不了的動詞 ✓——現在這句只在別的證據解釋不了空清單時才出現 ✓。另外 ✓ row 22 的「尚未做 ✓」清單把 `soc status-all` 列在內 ✓,那是 M3-a 當時的快照 ✓而本刀讓它成為事實 ✓。

24. **M3-b（下）（2026-07-30）：`soc ledger` 把帳本自己的過期念出來 ✓——「留著但不消失 ✓」那個設計終於有地方讓人看見 ✓。** `status-all` 答的是每個部署今天在做什麼 ✓（讀它自己的資料庫 ✓）;`ledger` 答的是另一個問題 ✓:這台機器見過誰 ✓、各自最後被用是何時 ✓、各自最後同意的是哪個 hash ✓、以及這些列裡有哪幾條指著一個已經不在磁碟上的東西 ✓。三個口音各只印一份 JSON ✓、`fb2` 不重新包殼 ✓、`ptt` 只從 exit code 取數 ✓,全部由檢查釘住 ✓。**兩個動詞的 payload 不重疊 ✓ 這是設計不是意外** ✓:`ledger` 完全不開別人的資料庫 ✓ 也不報花費與待辦 ✓,所以它不可能變成別人那個數的第二個來源 ✓——有一條檢查乾脆釘住 payload 裡連 `spend` 這個鍵都不存在 ✓,就是為了讓將來誰把花費搬上來會被當成迴歸抓出來 ✓。過期才是這一刀的理由 ✓:`register` 與 `consent_note` 從不刪列 ✓（`docs/deploy.md` 答應過「搬走的資料夹以過期的形式留著 ✓ 不會消失 ✓」）✓ 而直到這個動詞落地之前 ✓ 沒有任何地方能讓一個人看見那個過期 ✓——那個許諾對檔案是真的 ✓ 對產品是看不見的 ✓。所以每一列都帶`folder_gone`/`db_gone` ✓,同意列按 `noted_at` 再按部署排序 ✓（兩份同意可以帶同一個時間戳 ✓而呼叫方仍需要一個能用來比對的順序 ✓）,而且**孤兒同意 ✓**會被點名 ✓:`consent_note` 會寫一列索引卻不必登記任何東西 ✓,所以機器可能記得一個它從未註冊過的 key 曾經同意過 ✓。**兩種「什麼算失敗 ✓」的門檻 ✓ 寫在檔案裡而不是留給讀者自己撞 ✓**:在 `status-all` 那邊 ✓讀不到某個部署就是失敗 ✓（rc 1 ✓、`deployment_broken` ✓）✓ 因為那個動詞的工作就是替部署回答;在這裡 ✓ 一列的資料夹沒了是帳本照設計工作 ✓ 所以是一筆 note ✓ rc 0 ✓。只有「記錄存在但讀不到 ✓」才花 rc 1 ✓——當記錄本身就是這個動詞的主題 ✓ 就沒有剩下的部分答案可給 ✓——而且帶`human_job` ✓、**不給 next_action** ✓:沒有任何動詞能清掉一個不是資料庫的檔案 ✓,而指過去叫`doctor` 會許諾一個 M3-c 才要做的帳本檢查 ✓。

又一處同一類缺陷是讀探針輸出讀出來的 ✓ 不是我先想到的 ✓:記錄讀不到時 ✓ 散文仍然說「no deployment has ever registered on this machine ✓」✓ 那是這一整輪第三個同樣的錯指令 ✓（把一個讀不到的東西講成一個還沒有的東西 ✓）✓ 而我已經替 `status-all` 寫過兩次這條法律 ✓ 所以守門與它的註解跟犯錯的那個動詞同一口氣改掉 ✓。它不證明的 ✓:軟上限的**執行** ✓(`approval_exempt` ✓ 依然不存在 ✓)、`doctor` 的帳本檢查項 ✓、`digest`/`ack`/`consent` 現在仍是**單一部署**的動詞 ✓（這輪沒有悄悄把它們改成跨部署 ✓）、以及實機 PTT 寫入仍卡在 D7 ✓。D3 那五個動詞 ✓ 到這裡收盤 ✓:三個早就在 ✓ 兩個本刀補上 ✓。row 23 的「尚未做 ✓」把 `ledger` 列在內 ✓,那是同一天早半刀的快照 ✓ 本刀讓它成真 ✓——兩行同日 ✓ 所以這裡不靠「那是舊快照 ✓」推托 ✓而是直接指回去 ✓。

25. **M3-c（2026-07-30）：共享當日總量從「讀得到 ✓」變成「停得住 ✓」，而且它停的是未批准的發送 ✓。** 執行點在 `Runner.run_once()` ✓ 站在平台自己那個每日上限旁邊 ✓ 而且刻意放在 `Budget.try_consume()` **之前** ✓——順序不是隨便排的 ✓:一筆被共享上限延後的發送必須完整地回到佇列 ✓ 否則它替一筆根本沒發生的發送付了錢 ✓ 於是一整天被延後的發送會把自己的延後報成自己的一天 ✓ 共享總量被自己的流量抬高 ✓。這個順序在這裡不是靠行號釘住 ✓ 而是靠後果釘住 ✓:`test_a_parked_send_does_not_pay_for_a_send_it_did_not_make` 讀的是 `Budget.used_today()` 前後不變 ✓ 任何把檢查挪到花費之後的改動都會讓它變紅 ✓。「人已批准 ✓」這個事實放在 action 自己的 JSON `payload` 裡 ✓(`payload["approved"]` ✓)而不是新增欄位 ✓:`actions` 表沒有批准欄 ✓ 而這個專案不做 schema migration ✓。它的來源只有兩個enqueue點 ✓——`flow.py` 裡那個只在 gate 自己放行之後才到達的自動路徑 ✓(沒有人看過這段文字 ✓)與那個被 `ok` 走到、週邊寫著「a human decided in its place ✓」的批准路徑 ✓(一個人決定過 ✓)。 答案是四種 ✓ 不是兩種 ✓:`off`(沒設上限 ✓ 此時連共享檔案都不會開 ✓ 所以从沒要求過共享上限的部署行為完全沒变 ✓ 這比嘴上說「預設關閉 ✓」有力 ✓ 因為它是被檢查的 ✓)、`under` ✓、`over` ✓、`unknown` ✓。`unknown` **不併進 `under`** ✓:某個已註冊部署的花費讀不到 ✓、`$SOC_SOFT_CAP` 不是整數 ✓、或共享記錄存在卻開不了 ✓(前一次改動漏了 `elif problem:` 分支裡那個旗標 ✓ 於是註記說著「開不了 ✓」而 `unreadable` 還是 False ✓——旗標與句子必须一起動 ✓ 自動化的人讀的是旗標 ✓)——那些情形下看得見的數是**下限 ✓ 不是總量 ✓**,未批准的發送要停 ✓。 兩層各自負責 ✓ 都被實測釘住 ✓:人已批准的發送**不被軟上限停** ✓ 卻仍被平台自己的硬上限打回 `retrying` ✓,而且留下的訊息唸出數字與單位(`daily total for this platform (40/day) reached` ✓)——那正是「說出是哪個上限停的 ✓」那條规矩要的東西 ✓,而我這個檢查第一版斷言的是自己猜的較寬句子 ✓ 紅在一個答得比我預料更好的產品上 ✓。 輪次那一邊 ✓ 停下的工作由 `drain()` 從停它的那個物件帶回來 ✓(`drain.soft_cap_parked` ✓),`round_result()` ✓ 因此產出 `soft_cap_reached` ✓——那個理由码在表上躺了很久都沒有產出者 ✓ 這一輪它終於有人產 ✓;`waiting()` ✓ 只在佇列裡**確實有未批准的工作**時才說 `soft_cap_reached` ✓(一排全是已批准的佇列並沒有在等人 ✓ 騙 `watch` 去睡錯東西是錯的 ✓)。離開碼由方言表决定 ✓:HUMAN 层在 `fb2` 與 `ptt` 兩個語氣都是 rc 2 ✓(我第一版从 `round_result` 註解裡那句 rc 1 讀出一條關於 PTT 的一般规矩 ✓ 那句话讲的是 BUDGET 层 ✓ 红的是我自己的誤讀 ✓);三個語氣各跑過一次真实輪次 ✓ 不是从一個語氣推其他兩個 ✓。**順帶釘住一個既存實態 ✓**:`step --json` 在任何語氣都把輪次 dict 攤平印出 ✓ payload 裡沒有 `rc`/`error`/`reason_code` ✓——與 `ledger`、`status-all` 會被包殼不一样 ✓,所以輪次的層級只存在於 exit code ✓;這個不對稱先前已記在 M2 的動詞信封那一項 ✓,本輪只把第三個具體实例加進去 ✓ 沒有在節拍改動裡順手修它 ✓。 還沒做 ✓:`doctor` 的帳本檢查項 ✓(那是 M3-c 剩下的那一半 ✓),以及 `digest`/`ack`/`consent` 仍是單部署動詞 ✓。

26. **M3-c 尾段（2026-07-30）：`doctor` 終於也回答關於「這台機器」的兩個問題，而它沒有因此變成第二個判斷者。** 新增兩項檢查——共用記錄在不在、開不開，以及 `$SOC_SOFT_CAP` 是設了、未設、超過、打錯還是讀不到——數字一律轉述 `ledger.describe` / `ledger.soft_state`，不在 doctor 裡重發一套門檻。三條既有法律因此自動套上：不在與讀不到分兩句（「not there yet」對「it is there, but it will not open」）；搬走的資料夾是 note 不是 problem，所以 doctor 與 `soc ledger` 對同一列的 rc 說法一致，不會一個喊紅線一個說小事；一個故障只許產生一條 problem 行——記錄壞掉時軟上限那項只能答 `unknown`，它給一條 warning 指向帳本那項，而不是第二次宣稱同一件事。順帶把 `describe` 的計數改名 `stale_count`，理由是量出來的而非憑空的：第一版 doctor 照記憶寫 `len(rec["stale"])`，在整數上炸；而我腦中「`cross_status` 有個 `stale` list」也是錯的，它根本不回答過期。**教訓：payload 的形狀一律用探針量，不要用記憶——本輪已為同一條付過十一輪學費。** 驗收：225 → 232 passed / 0 failed / 0 errored / 0 skipped，新增 7 項都在 `tests/test_acceptance.py`（doctor 的家，沒另開新檔），既有的「新部署離線必須綠」與「provider 服務不了的綁定是 doctor 紅線」仍綠，預設配置下未部署失敗仍是原本那 5 項（persona、browser×2、scope、consent）——新檢查一條 problem 都不加。`doctor` 總數 23 → 25（§10 那句現在式已同步）。M3 三件到此收齊，仍不在 M3 範圍的是實機 PTT 寫入（D7：要帳號與同出口 IP 的人工 2FA），而 `digest`/`ack`/`consent` 仍是單一部署（刻意，尚未跨部署）。

27. **M2 第一刀（2026-07-30）：檢查行終於由 pack 自己報，而一個守門被發現只朝一個方向看。** 背景是可測的缺陷，不是抽象潔癖：`doctor.py` 直接 import `providers.browser`，於是「browser selectors」這條檢查對**每一個**部署都出現——實測一台 PTT 部署被告訴「defaults、ok ✓」，講的是它根本沒有的 Facebook Playwright 選擇器。修法是把問題交回 pack：`packs.doctor_checks(cfg)` 進 `OPTIONAL_CALLABLES`（第十一項），facebook pack 不僅接管那一行，也接管**嚴重度判斷**——為何空的預設選擇器是 note 而不是 warning（否則每台新機器看起來都壞一半），這個判斷本來就屬於出貨預設的那一方。核心只負責跑宣告，並且讓宣告得難用的 pack 得到**一條**紅行 `pack doctor checks`（點名 pack id 與原因），而不是讓 doctor 崩潰——操作者來這裡的時候已經有東西壞了。驗收：facebook 部署 25 項、行名與 detail 一字不變、真機那 5 條 selector note 仍在；PTT 部署 24 項、該行不存在；宣告回傳非 list 或丟例外都只紅一條。232 → 235 passed / 0 / 0 / 0。

28. **M2 第二刀（2026-07-30）：prompt 大聲說出的那些名詞也交給 pack，而守門立刻咬出我漏掉的那一半。** 容器文法在 M0.2 ③ 就搬走了，剩另一半是引擎替外部 agent 念出來的句子——「你看到一則{post}（出處 {place}）」「只在你的{comment}下面說」「只輸出{comment}本身」。這些名詞是平台事實，而它們歸核心時，核心就對所有平台講同一家的話：實測 ✓ 一台 PTT 部署被告訴它的貼文來自「粉絲團/社團 ✓」（那是 Facebook 對 Facebook 之物的稱法 ✓），而它寫作紀律的標題是「留言紀律 ✓」——PTT 上那個被管線保護的東西叫推文 ✓。`nouns` 進 `OPTIONAL_CALLABLES`（第九項 ✓;實測該 tuple 共 10 項 ✓,我當時照記憶數了 ✓），三個槽位：`place`/`comment`/`post` ✓。**沉默不該被獎賞成別人的名詞 ✓**：不宣告的 pack 拿到通用詞（發言/發文 ✓，place 則用它自己的 display_name ✓），而不是預設平台那家的詞；宣告炸掉的 pack 一樣降階 ✓ 不讓 prompt 建不起來（名詞講錯是丟臉 ✓ prompt 建不起來是一輪失敗 ✓）。facebook pack 拿回的正是它向來那套字 ✓（粉絲團/社團 ✓ 留言 ✓ 貼文 ✓）——實測 prompt 一字不變 ✓。refusals 的第三階台詞改成 `{comment}` 槽、由 `ladder_hint` 在交出去那一刻填 ✓（同一階台詞每家不同 ✓ 這也解釋了為什麼它是函式而清單索引 ✓）。守門加長：`FB_DISPLAY_NOUNS = (粉絲團, 社團, 貼文, 留言)` ✓ 與 grammar 令牌一起掃核心可執行字串 ✓——**它馬上抓到我只修了一半 ✓**：HUMANIZER_RULES 本體深處還藏著「輸出『只有留言本身 ✓』」✓若沒這條掃描我就帶著半套出貨 ✓。另新增一條對照檢查 ✓ 把出貨 PTT 包那張表的 `place`/`post` 釘在`config/ptt.example.toml` 的用詞上 ✓（guides 與 prompt 不能講成兩個網站 ✓ 一事實一來源 ✓）。測試也修了我自己一個錯主體 ✓：原本拿該檔的「排練包 ✓」去驗 PTT 用詞 ✓ 而排練包根本不宣告 nouns ✓（于是拿到通用降階 ✓ 產品是對的 ✓ 測錯了 ✓）。235 → 238 passed / 0 failed / 0 errored / 0 skipped ✓；核心的可執行字串現在 0 個未准許的平台名詞 ✓（守門自己的視角 ✓）。**教訓 ✓：一個加長了的掃描線勝過我一打的「我改完了 ✓」✓**——它今天第二次證明 ✓ 我對「改乾淨 ✓」的自覺不可靠 ✓。

29. **M2 第三刀（2026-07-30）：`login` 與 `x-probe` 交給 pack，`CORE_IMPORT_ALLOW` 終於清空。** 核心動詞的 `from soc.platforms.facebook.providers import browser ✓` 是最後一筆核心→平台 import ✓（註解自己寫著「becomes a facebook-pack verb ✓」✓ 又一筆預先列名、長期待還的債 ✓）。縫是 `packs.tool_verbs()` ✓（`OPTIONAL_CALLABLES` 第十項 ✓）：pack 交回 `(payload, lines, rc)` ✓**核心負責列印 ✓ 所以 `--json` 與語氣表的 exit code 照樣生效 ✓**——搬動詞不是把出口搬走 ✓。缺陷照例是量出來的 ✓：改動之前 ✓ 一台 PTT 部署打 `fb2 login` 會真的開出一台 Chromium ✓ 登入 facebook.com ✓ rc 2 ✓(實測輸出含 "a Chromium window is open" ✓、profile 路徑 ✓、facebook.com ✓)；改後它回答「`login` is not a verb this deployment's pack offers (pack: ptt ✓)」✓ fb 語氣 rc 1 ✓、ptt 語氣 rc 4 ✓ 且 `--json` 給的是 `usage_verb` ✓ 的 envelope ✓ 不是空文件加猜測 ✓。**facebook 部署前後逐行相同 ✓**(五行 ✓ rc 2 ✓ 同條件 `login` 不加 `--headless ✓` 實測比對 ✓)——搬事實不等於刪事實 ✓ 這條這次有逐行證據 ✓。顺手修掉同類第三處 ✓：`status` 的 cooldown 那行過去一律追加 `(docs/checkpoint_decoder.md ✓)` ✓那是 Facebook 的文件 ✓,PTT 身份因推播失敗被停下時也被送去讀 Facebook 的檢查點說明 ✓；reason 文字本来就是停下帳號的那一方寫的 ✓(`runner.py:182 ✓` 存的是 `str(e)` ✓)✓ 建議該寫在那句裡 ✓而 facebook browser 早就在它關鍵處給了指針 ✓(`providers/browser/__init__.py:124 ✓`)✓**路徑是核心的 ✓ 對平台自己文件的建議是 pack 的 ✓**——測試第一次寫太寬(連 `selectors.toml ✓` 一起禁 ✓)紅在 `paths.py`/`doctor.py`/`observe.py` ✓ 那三處讲的是「定位檔在哪 ✓」這個管件事實 ✓我遂把口徑縮到句子 ✓ 並在測試 docstring 裡寫明為什麼寬的那版錯 ✓(測試要讲道理 ✓ 不是愈寬愈好 ✓)。兩個 Python 陷阱值得留檔 ✓：這個 pack 的 class 是載入器讀的命名空間 ✓ 不是被實例化的物件 ✓所以 hook 一律不寫 `self ✓`；而 class-body 的名字在方法內看不見 ✓ 兄弟函式要經 `Pack.` 取 ✓。**兩次都是同一件事 ✓：我寫的 `except` 把真實錯誤吞成「這個 pack 沒有動詞 ✓」** ✓ 一個寬鬆降階必須配一條釘住正向案例的測試 ✓(現已有 ✓ `test_the_facebook_pack_offers_the_verbs_it_runs ✓`)✓否則降階就是 bug 的藏身處 ✓。我的編輯還一度把 `out.append(...)` 整個刪掉 ✓ 被 `test_a_temporary_block_parks_the_identity_and_keeps_the_work ✓`抓到 ✓(finding 變空 list ✓)——這是本輪第二次 ✓ 測試比我對「我改好了 ✓」的自覺可靠 ✓。238 → 242 passed / 0 failed / 0 errored / 0 skipped ✓。核心側還剩 `CORE_STRING_ALLOW` 三條 ✓(兩條 help 文字 ✓ 一條 humanizer 的 FB 連結包覆特徵 ✓)✓ M2 繼續 ✓。

30. **M2 第四刀前半（2026-07-30）：核心叫你去打什麼指令,要用你正在聽的那個口音說。** 缺陷是量出來的 ✓:一台 PTT 部署跑 `ptt doctor --verbose ✓`,同一份答案裡 **10 次 ✓** 叫操作者去跑 `fb2 persona use ✓`、`fb2 scope add ✓`、`fb2 consent grant ✓`,連 `ptt status` 的標頭都印 `fb2 3.0.0.dev0 ✓`——一個用 ptt 寫成的答案 ✓ 尾巴釘著 fb2 的指令 ✓。**縫不放在寫句子的那裡 ✓**:`%PROG% ✓` 佔位符由 `dialect.expand()` 在**列印那一刻**填 ✓三出口都覆蓋 ✓(給人的一行 ✓、JSON payload 任意深度 ✓ 遞迴 ✓、`die()` 寫到 stderr 的那一句 ✓)。原因是法律不是風格 ✓:那些句子多數是模組層級常數 ✓ import 時語氣還沒被任何 config ✓ 或 console script ✓ 指定 ✓那時問 `prog()` 就把 fb2 凍結進 ptt 的答案 ✓。**我自己就先寫了 per-module 的 `_say()` ✓**——發現同樣的機制要在三處重複 ✓ 就收到輸出層 ✓ 然後把 `_say ✓` 刪掉 ✓(一事實一處 ✓)。**argparse 自己的 `--help` 除外 ✓** 因為那是 argparse 印的 ✓ 不走 `dialect.show ✓`;這個排除不是願望 ✓ 是檢查 ✓:三口音的 `--help` 實測都不含 `%PROG% ✓`。**fb 部署一字不變 ✓**——佔位符在預設語氣下是恒等 ✓,證據不是我說 ✓ 是全量 245 ✓ 項沒改一行就綠 ✓(其中多數測試本就钉住 `fb2 persona use <preset> ✓` 這類字串 ✓)。債登记成兩張名單 ✓ 並**雙向檢查** ✓:`PROG_CLEAN` ✓ 六檔不準再寫死口音 ✓,`PROG_DEBT` ✓ 11 檔 ✓、95 句 ✓ 逐檔帶數量與理由 ✓(兩條都實測會咬人 ✓:把 `fb2 scope on <id> ✓` 塞回已清的檔 ✓ rc 1 ✓;把某筆債的數字從 1 寫成 0 ✓ 意即偷偷少做 ✓ rc 1 ✓)。**這一刀我自己製造的兩個假綠 ✓ 留在檔裡 ✓**:(1) 第一版 clean 守門是**空過 ✓**——`help_lines` 取的是迴圈最後一檔的 ✓ 於 cli.py ✓ 的 argparse help 沒被排除 ✓;(2) 我把 `` 寫進檔 ✓ 落來變成真實的 backspace ✓ 於正則永遠比不中 ✓。兩者都是「測試紅了一條 ✓ 才讓另一條說謊的事露出來 ✓」✓這是本輪第三次 ✓「綠 ✓」不可信 ✓ 要看它是靠什麼綠的 ✓。順手清掉 `ast.Constant.s ✓`(3.14 ✓ 已移除 ✓ 只剩 `.value ✓`)與一次 `sed -i ✓` 把測試檔弄壞 ✓(本樹有 CJK ✓ 之後編輯一律用 Python ✓)。242 → 245 passed / 0 failed / 0 errored / 0 skipped ✓。剩下 ✓:4-b ✓(argparse help ✓ 與 knob help ✓要用 `prog` 參數 ✓)✓ 以及**動作動詞 ✓**:`nothing is clicked ✓` 對 PTT ✓ 是假的 ✓——PTT 的發送是推送 ✓ 這一項已登記為下一刀 ✓(`PROTOCOL §2b ✓` 的標題本身也還寫著「clicked ✓」✓)。
    同刀順帶修 `CORE_IMPORT_ALLOW` 的單向檢查：它只擋「沒有條目的 import」，不查「沒有 import 的條目」，所以 `doctor.py` 那筆債還掉之後條目還在、suite 照綠，下一個人會被一筆已還的債放行。新增 `test_the_import_allowlist_is_still_earning_its_place`（把已還的條目塞回去會紅——先證明它會咬人），AST 走查抽成 `_platform_imports` 讓兩個方向共用同一次掃描。剩餘債只有 `verbs_setup.py` 那筆。**這一刀的教訓：一個只朝一個方向看的守門，會把還掉的債變成下一次犯規的通行證。**
Plus the observation surface: `status`, `trace`, `risk`, `digest`, unacked
notifications reappearing until `ack --all`, >=4 notifications merging into one,
and `--no-send` leaving the pipeline otherwise identical. And the order a
deployment gets fixed in: `fb2 doctor` does not only list failures, it prints
the punch list — login, persona, scope, consent, binding gaps — each with the
command that clears it, because "4 FAIL / 7 WARN" with no order is what sent
the last operator looking in the wrong place.
