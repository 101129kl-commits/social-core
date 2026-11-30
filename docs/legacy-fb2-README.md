# Historical note: the original fb2 v2.0.0 README

This file is kept for history only. It described the **frozen** repository
`D:/fb-tools-2` before the monorepo split, and its paths (`fb2/...`) no
longer exist here. Do not use it to learn the current layout or behaviour.

Start instead with:

- `README.md` — current overview and quick start
- `docs/PROTOCOL.md` — current behaviour contract
- `docs/PLAN-v3.md` — current design and pack contract
- `docs/HANDOVER.md` — where the work stands now

The idea preserved from that README is still the core idea here: one
SQLite database, one queue, one pacer; the tool patrols, gates and records,
while the model that writes replies lives outside and communicates through
work orders. Everything else in this repo has moved or grown since then.
