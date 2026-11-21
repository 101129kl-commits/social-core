# fb2 — Facebook engagement core, with the brain outside
> **歷史文件**:這是 `D:/fb-tools-2`(fb2 v2.0.0)的原始 README,原樣搬進 `docs/`,只改模組路徑。現行入口與進度見 repo 根目錄的 `README.md`,實作契約見 `docs/PLAN-v3.md`。

[English](README.md) | [繁體中文](README.zh-TW.md)

One package, one SQLite, one queue, one pacer. `fb2` reads Facebook through a
pluggable provider, turns what it finds into **work orders**, and waits for an
outside model to answer them. It never calls a model itself: the intelligence is
whatever agent you already run, and the interface to it is a prompt plus a
verdict plus a sentence.

The point of that split is boring reliability. A tool that thinks cannot be
debugged by reading its state; a tool that *records* can. Every decision here is
a row you can `fb2 trace`.

## The loop an agent runs

```bash
fb2 step --json                      # patrol, send what is due, open jobs
fb2 answer <id> --verdict ai_auto --reason "..." --json    # triage
fb2 answer <gen_id> --text "..." --json                    # write the reply
fb2 ok <draft> | fb2 no <draft> --reason "..."             # approvals it held
fb2 ack --all                        # you delivered the notifications
```

Five commands a round, and the pacer — not the agent, not a cron script —
decides when anything actually leaves: lognormal gaps, daily and hourly caps,
active hours, weekend rest. `fb2 status --json` reports the proof
(`gap_audit_cv`), because "we pace like a human" is a claim, not a metric.

## Layout

```
fb2/                 core: scout, work orders, gate, pacer, scope, observe
  providers/         browser | api | file_import | fake (entry-points)
  shared/            vendored: humanizer, pacing, queue store, audit
skill/SKILL.md       what the outside agent reads before answering a job
docs/PROTOCOL.md     the contract (verbs, rc, orders, bindings, invariants)
docs/deploy.md       fresh machine: install, init, doctor, login, scope
docs/live-check.md   the real machine: browser, login, selector drift,
                     consent, the first 48 hours
config/config.toml   bindings, limits, gate rules, scout tempo  (commented,
                     human-owned; a verb never rewrites it)
config/local.toml    the machine-written layer: only the settings `fb2 config
                     set` and `fb2 onboard` have changed, key by key
data/                sensitive words, notables seed, persona presets
tests/               24 scenarios + 9 wiring + 9 verbs + 11 operator/data
                     + 6 consent checks
```

## Start here

```bash
python -m fb2 doctor --json    # free, offline, nothing installed yet: what is missing
python -m venv .venv && .venv/Scripts/pip install -e .      # or bin/pip on unix
.venv/Scripts/python -m playwright install chromium
fb2 init && fb2 doctor && fb2 scope add <url> && fb2 persona use gentle_auntie
fb2 consent grant          # until a person agrees to the settings, nothing is
                           # clicked: the deployment patrols, gates and queues
                           # and records `no-send`, and `status` says so
fb2 step --json
python -m pytest -q        # 59 checks offline, no browser, no network
```

An outside agent that has collected the answers can do `init` plus scope,
persona, goal, caps and consent in one call: `fb2 onboard --url ... --persona
... --goal ... --set ... --consent "what you read"` prints the difference it
made and the list of what is still waiting, and turns sending on only when
`--live` says to.

`fb2` is installed by `pip install -e .`; `python -m fb2` does the same thing
without installing, which is why the very first command above needs nothing
downloaded: `doctor` resolves built-in providers from a shipped table and
tolerates a missing playwright, so it can tell you what is missing before you
spend ten minutes on a 100 MB chromium download.

## What is deliberately not here

No dashboard generator, no second queue, no per-provider sleep, no migration
from the old `army.db`, no `policy.toml` DSL (rules are `[[rule]]` tables in
config), no LINE/Discord adapters (approvals are rows; the delivery channel
belongs to the agent), no LLM anywhere in the core, no absolute paths, and no
silent provider fallback — a binding that cannot serve its purpose is a red
`fb2 doctor` line, not a surprise three weeks later. There is no `db restore`
verb either: a deployment is a folder, so bringing one back means copying the
folder back — logins, personas and the consent ledger included.
