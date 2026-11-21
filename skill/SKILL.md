---
name: fb2
description: Facebook engagement core with no brain inside. fb2 patrols, gates,
  paces and records; the model that writes replies lives outside the tool and
  talks to it through work orders. Read this before answering `fb2 tasks`.
---

# fb2 — the round you run, in five commands

You are the brain. fb2 never calls a model: it reads Facebook, decides what may
be sent (gate), when (pacer) and where (scope guard), then hands you the jobs
that need judgement. Everything you need to know arrives in `tasks`.

```
fb2 step --json           # one round: patrol, send what is due, open jobs
fb2 answer <id> --json …  # answer one job (flags depend on order_kind)
fb2 ok <draft> | no <draft> --reason …   # release or refuse a held draft
fb2 ack --all             # you delivered the notifications in chat: close them
```

That is the whole daily loop. `fb2 watch` runs `step` forever and holds the
lock, so a parallel `step` refuses (rc 1) instead of doubling the tempo.

## Reading a job

`fb2 tasks --json` → each item has `order_id`, `order_kind`, `answer_with`
(the exact flags to answer with) and, for `gen`, the `prompt` plus `persona`
and `goal`. The prompt already contains the event, its container, the notables
record and the persona — do not go looking for context, and do not invent any.
The prompt is re-rendered on every ask, so a `fb2 goal set` or `fb2 persona
style` mid-batch applies to the next answer without reopening the job.

Order kinds: `triage` (reply at all? `--verdict ai_auto|ai_notify|manual|skip`
+ `--reason`), `gen` (write it: `--text`), `notables` (who is this person:
`--notable-status` + `--evidence`), `risk` (what you did: `--reason`).

## Rules that are not suggestions

- Answer with a `--reason`. It is what `fb2 trace` and the digest show a human
  later; a verdict without a reason is rejected.
- A verdict of `ai_auto` is a prediction, not a permission: the gate still
  holds anything long, sensitive, first-seen, or about a `notable`. Trust the
  gate — it is the part that has run for months.
- rc 2 = needs a human. Stop retrying that event; tell the user, then
  `fb2 ok`/`fb2 no` when they decide. rc 5 = today's read budget is gone, stop
  reading, nothing is broken. rc 1 = bad config or the lock is held: fixing
  that is your job, retrying is not.
- If `status` shows a cooldown whose reason says **checkpoint** or
  **block banner**, a human has to act: FB is asking the session itself to
  prove it is human. `fb2 resume` reopens the queue; it does not make FB
  believe anything. Quote the reason to the user — it is stored precisely
  so you know which of the two happened.
- `dry_run: true` in `status` means nobody has agreed to these settings yet:
  patrol, gate, drafts and the queue all run, and nothing is clicked. `fb2
  consent show` prints what is waiting; only a human grants it. Never yourself.
- Never send by hand. A comment that did not go through `fb2 answer` skipped
  the gate, the dedup memory and the pacing — and pacing is what makes the
  account look like a person.
- `notable` people get no AI reply, no exceptions. If you are unsure who is in
  front of you, answer the `notables` job instead of guessing.

## When something looks wrong

`fb2 status --json` (budget, queue, holds, gaps, `dry_run`), `fb2 risk --json`
(data only; acting is yours), `fb2 trace e<id>` / `find "text"` / `log
--events` / `db tables`, no shell, `fb2 doctor --json` on a new machine first.
The day's `digest` rides inside `step`: relay it, no job asks (`fb2 digest`).

Do not edit `state/` by hand, do not add absolute paths to `config/`, and do
not ask fb2 to be clever: it is the part that must stay boring.
