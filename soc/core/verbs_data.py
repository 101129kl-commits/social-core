"""The verbs a person (or the agent speaking for one) uses to run, inspect and
change a deployment: `find`, `log`, `db`, `config`, `consent`, `onboard`.

These are cold verbs — the hot loop stays `step -> answer -> ok|no -> ack`.
They exist because the tool already knows the answers to "where is that
comment I replied to?", "why did nothing go out today?", "how big is the
database and what would deleting old payloads cost?", "is this key spelled
right, and what does it do?", and "what exactly did I agree to?". Before this
module the only way to ask was to grep a text file or open a SQLite shell,
which means in practice nobody asked.

Two rules kept from the rest of the codebase: nothing here calls a model, and
nothing here decides policy by itself — a verb either reports what is, or
does exactly what it was told and shows you the difference it made.
"""

import json
import sqlite3
import time
from pathlib import Path

from . import (briefing, campaign, consent, doctor, knowledge, knobs, observe,
               packs, research, upkeep)
from .config import load as load_config
from .state import State
from .util import die, fmt_table, human_ts, parse_ts, trunc

# the one printer, shared by name rather than copied. It used to be worth a
# comment ("importing rather than copying is the point"); since ⑤ it is worth an
# assertion, because three output voices now have to agree about what `--json`
# means and not merely about human-vs-machine, and two of the three copies of
# this function had already started answering that question differently.
# `tests/test_core_result.py` checks that `cli._show`, this name, and
# `dialect.show` are one object.
from .verbs_setup import _show


# ------------------------------------------------------------------ helpers
def _since(spec, now=None):
    """'7d' / '36h' / '45m' / '2026-11-05' / '3 天前' -> an epoch.

    `facebook find --since 7d` and `facebook log --since 36h` are the two flags an
    operator reaches for first, so accepting both spellings of "how far back"
    (a duration and a date, including the Chinese relative labels the scraped
    timestamps already use) is worth the few lines.
    """
    if not spec:
        return 0.0
    now = now or time.time()
    text = str(spec).strip().lower()
    for suffix, seconds in (("s", 1), ("m", 60), ("h", 3600), ("d", 86400),
                            ("w", 604800)):
        if text.endswith(suffix) and len(text) > len(suffix):
            body = text[:-len(suffix)].strip()
            try:
                return now - float(body) * seconds
            except ValueError:
                break
    if text.endswith("秒"):
        return now - _num(text[:-1]) * 1
    if text.endswith(("分鐘", "分钟", "分")):
        body = text.rstrip("分鐘分 ")
        return now - _num(body) * 60
    if text.endswith(("小時", "小时", "小时", "点")):
        body = text.rstrip("小時小时点 ")
        return now - _num(body) * 3600
    if text.endswith(("天", "日")):
        body = text.rstrip("天日 ")
        return now - _num(body) * 86400
    stamp = parse_ts(text)
    return float(stamp) if stamp else now - 7 * 86400.0


def _num(text):
    words = {"半": 0.5, "一": 1, "两": 2, "兩": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "几": 3, "幾": 3}
    text = str(text).strip()
    if text in words:
        return words[text]
    try:
        return float(text)
    except ValueError:
        return 3.0


def _bytes(n):
    n = float(n or 0)
    for unit, size in (("GiB", 1073741824), ("MiB", 1048576), ("KiB", 1024)):
        if n >= size:
            return f"{n / size:.1f} {unit}"
    return f"{int(n)} B"


# --------------------------------------------------------------------- find
def cmd_find(app, a):
    """Search what was scraped, what was drafted and what was sent."""
    sources = ["event", "draft", "send"] if a.source in ("", "all") else \
        [s.strip() for s in str(a.source).split(",") if s.strip()]
    since = _since(a.since)
    view = app.st.search(needle=a.needle or "", kind=a.kind or "",
                         container_key=a.container or "", author=a.author or "",
                         since_s=since, limit=a.limit, sources=sources)
    hits = view["hits"]
    rows = [{"#": f"{h['source'][0]}{h['id']}", "when": human_ts(
        h.get("ts") or 0, app.cfg.tz)[:16], "source": h["source"],
        "kind": h["kind"], "author": trunc(h.get("author") or "", 16),
        "text": trunc(h.get("text") or "", 60),
        "status": h.get("status") or "", "where": trunc(
            h.get("container") or h.get("url") or "", 26)} for h in hits]
    payload = {"needle": a.needle or "", "hits": hits, "rows": rows,
               "count": len(hits), "filters": view["filters"],
               "skipped": view["skipped"]}
    # "0 hits" with no next step is a dead end for an agent: either nothing has
    # been read yet, or it has and this is simply not in it. Those want
    # different commands, and the tool knows which one applies.
    if hits:
        payload["next"] = [h["follow"] for h in hits[:3]]
    elif not sum(app.st.stats()["events"].values()):
        payload["next"] = ["@PROG@ step --json", "@PROG@ notable seed"]
    else:
        payload["next"] = ["@PROG@ find --source drafts", "@PROG@ log --stream audit"]
    lines = [f"{len(hits)} hit(s) for {a.needle!r} "
             f"(sources {', '.join(sources)}"
             + (f", kind={a.kind}" if a.kind else "")
             + (f", container={a.container}" if a.container else "")
             + (f", since {human_ts(since, app.cfg.tz)[:16]}" if since else "")
             + ")"] if not a.json else []
    lines += [fmt_table(rows) or "(no table)"]
    if hits:
        lines.append("follow one:  " + "   ".join(
            {h["follow"] for h in hits[:3]}))
    else:
        lines.append("nothing matched: " + "   ".join(payload["next"]))
    for why in view["skipped"]:
        lines.append(f"  note: {why}")
    _show(a, payload, *lines)
    return 0


# ---------------------------------------------------------------------- log
def cmd_log(app, a):
    """Ask the append-only streams a question, in data."""
    since, until = _since(a.since), _since(a.until)
    view = observe.log_view(app.cfg, event=a.event or "", stream=a.stream,
                            since_s=since, until_s=until, grep=a.grep or "",
                            ident=a.id or "", limit=a.limit,
                            fields=(a.fields or "").split(",") if a.fields
                            else None)
    if a.events:
        payload = {"vocabulary": view["vocabulary"], "count": view["count"]}
        _show(a, payload,
              *[f"  {n:6} {name}" for name, n in
                sorted(view["vocabulary"].items(), key=lambda kv: -kv[1])[:40]]
              or ["(no events yet)"])
        return 0
    lines = observe.log_lines(app.cfg, view)
    head = (f"{view['count']} record(s) from {'+'.join(view['streams'])}, "
            f"showing the last {view['shown']}")
    if a.since or a.until:
        head += (f"  [{human_ts(since, app.cfg.tz)[:16]} .. "
                 f"{human_ts(until, app.cfg.tz)[:16] if until else 'now'}]")
    _show(a, view, *(([head] + (lines or ["(nothing matched)"]))
                     if not a.json else []))
    return 0


# ----------------------------------------------------------------------- db
def cmd_db(app, a):
    """Size, rows, backup, prune, and a guarded read-only query."""
    st = app.st
    action = a.action
    if action == "tables":
        info = st.db_info(app.cfg.retention)
        info["last_prune_day"] = st.kv_get("prune_last_day")
        forced, _s = upkeep.over_budget(app.cfg)
        info["over_budget"] = forced
        rows = [{"table": name, "rows": n}
                for name, n in sorted(info["tables"].items())]
        r = info["retention"]
        _show(a, info,
              f"{info['path']}  {_bytes(info['size_bytes'])}  "
              f"{info['rows']} rows",
              fmt_table(rows) or "(empty database)",
              f"events: {info['events_rows']} rows, "
              f"{info['events_with_raw']} still carrying the raw payload, "
              f"oldest {human_ts(info['events_oldest'], app.cfg.tz)[:16]}",
              f"retention: raw payload {r.get('events_days')}d, settled "
              f"drafts {r.get('drafts_days')}d, logs {r.get('audit_days')}d, "
              f"cap {r.get('max_db_mb')} MiB "
              f"(0 = keep forever; `@PROG@ config explain retention.events_days`)",
              f"a prune now would clear {info['prunable']['events_raw_rows']} "
              f"payload(s) ({_bytes(info['prunable']['payload_bytes'])}) and "
              f"drop {info['prunable']['draft_rows']} settled draft(s) — "
              f"`@PROG@ db prune --dry-run`",
              f"last pruned: {info['last_prune_day'] or 'never'}"
              + ("  OVER BUDGET" if forced else ""))
        return 0
    if action == "prune":
        ret = {}
        if a.events_days is not None:
            ret["events_days"] = a.events_days
        if a.drafts_days is not None:
            ret["drafts_days"] = a.drafts_days
        if a.audit_days is not None:
            ret["audit_days"] = a.audit_days
        if a.dry_run:
            got = upkeep.preview(app.cfg, st, ret or None)
            lines = [f"a prune with retention {got['retention']} would:",
                     f"  clear {got['cleared_payloads']} raw payload(s) = "
                     f"{_bytes(got['payload_bytes'])} (skeleton rows stay, so "
                     f"@PROG@ trace still works)",
                     f"  drop {got['deleted_drafts']} settled draft(s) "
                     f"(pending/queued drafts are never touched)"]
            for name, res in (got["logs"] or {}).items():
                res = res or {}
                if res.get("note"):
                    lines.append(f"  {name}.jsonl: {res['note']}")
                else:
                    lines.append(f"  {name}.jsonl: drop {res.get('dropped', 0)}"
                                 f" line(s), keep {res.get('kept', 0)}")
            lines.append(f"  database is {_bytes(got['size_bytes'])}"
                         + ("  (over budget: a real prune tightens harder)"
                            if got["over_budget"] else ""))
            lines.append(got["note"])
            _show(a, got, *lines)
            return 0
        got = upkeep.prune(app.cfg, st, ret or None, why="manual")
        if a.vacuum:
            size = st.vacuum()
            got["after_vacuum_bytes"] = size
        _show(a, got,
              f"cleared {got['cleared_payloads']} raw payload(s) "
              f"({_bytes(got['payload_bytes'])}), dropped "
              f"{got['deleted_drafts']} settled draft(s)",
              *[f"  {name}.jsonl: {(res or {}).get('dropped', 0)} dropped, "
                f"{(res or {}).get('kept', 0)} kept"
                + (f"  (skipped: {res['skipped']})"
                   if (res or {}).get("skipped") else "")
                for name, res in (got["logs"] or {}).items()],
              f"database {_bytes(got['size_before_bytes'])} -> "
              f"{_bytes(got['size_after_bytes'])}"
              + (f"  after VACUUM: {_bytes(got.get('after_vacuum_bytes', 0))}"
                 if a.vacuum else "  (run `@PROG@ db vacuum` to hand the freed "
                                  "pages back)"),
              "the prune is recorded in work.jsonl, so a later question about "
              "what went away has a timestamp on it")
        return 0
    if action == "vacuum":
        size = st.vacuum()
        _show(a, {"vacuumed": True, "size_bytes": size},
              f"VACUUM done: {app.cfg.paths.db} is now {_bytes(size)}")
        return 0
    if action == "backup":
        dest = a.dest
        try:
            with sqlite3.connect(str(dest)) as target:
                app.st.db.backup(target)
            size = Path(dest).stat().st_size
        except sqlite3.Error as e:
            die(f"backup to {dest} failed: {e}", 1)
        _show(a, {"backup": str(dest), "size_bytes": size},
              f"wrote {dest} ({_bytes(size)}) — the Playwright profile and the "
              f"this deployment's personas live beside the database, so "
              f"copy the state/ folder; `@PROG@ persona new --shared` writes to "
              f"the machine-wide pool instead ($SOC_PERSONAS)")
        return 0
    if action == "sql":
        sql = " ".join(a.query).strip().rstrip(";")
        low = sql.lower()
        if not (low.startswith("select") or low.startswith("with")
                or low.startswith("pragma")):
            die("db sql is read-only by guard: the statement must start with "
                "SELECT, WITH or PRAGMA. For writes, use the verbs — they "
                "know the invariants (@PROG@ notable upsert, @PROG@ scope add, "
                "@PROG@ config set)", 1, reason="usage_argument")
        if low.startswith("pragma") and "=" in low:
            die("db sql is read-only: PRAGMA ... = ... would change the "
                "database (journal_mode and friends are the app's to set, not "
                "a query's)", 1, reason="usage_argument")
        if ";" in sql:
            die("db sql takes one statement; a semicolon in the middle usually "
                "means the shell ate your quoting", 1,
                reason="usage_argument")
        try:
            cur = app.st.db.execute(sql)
            rows = cur.fetchall()
        except sqlite3.Error as e:
            die(f"the database says: {e}", 1)
        cols = [d[0] for d in (cur.description or [])]
        data = [{c: (str(r[i])[:60] if r[i] is not None else "")
                 for i, c in enumerate(cols)} for r in rows]
        _show(a, {"columns": cols, "rows": [dict(zip(cols, [str(v)[:200] for v
                                                          in r]))
                                            for r in rows], "count": len(rows),
                  "sql": sql},
              f"{len(rows)} row(s)",
              fmt_table(data) or "(no rows)",
              "  (read-only guard: @PROG@ will not write through this door)")
        return 0
    # `unknown <what> action` is the one family where the reason is certain
    # without reading the message: the verb exists, the sub-command does not, and
    # that is "you asked wrong" in every platform's language (facebook still exits 1,
    # because that is what its table says a bad argument is; a PTT caller gets the
    # rc 4 its own contract defines). A `die(str(e), 1)` next to a caught
    # exception keeps the broad reading instead: the failure arrives as prose, and
    # guessing a reason code out of a message string is how a diagnostic starts
    # lying about what it knows.
    die(f"unknown db action {action}", 1, reason="usage_argument")


# ------------------------------------------------------------------- config
def cmd_briefing(app, a):
    """The scheduled background: what is collected, how fresh, and the exact
    block a drafting model will see."""
    if a.action == "refresh":
        out = briefing.refresh(app.cfg, app.st, force=bool(a.all))
        lines = []
        if not out["enabled"]:
            lines.append("[briefing] enabled = false: nothing was fetched "
                         "(`@PROG@ config set briefing.enabled true`)")
        elif out["skipped"] == ["no sources configured"]:
            lines.append("[briefing] enabled but no [[briefing.source]] is "
                         "configured; add one in config.toml")
        elif not out["refreshed"] and not out["errors"]:
            lines.append("nothing was due; --all fetches every source now")
        for name in out["refreshed"]:
            lines.append(f"refreshed {name}")
        for err in out["errors"]:
            lines.append(f"FAILED {err}")
        if out["enabled"]:
            nxt = out.get("next_due_s")
            lines.append(f"{out['items']} fresh item(s) in the prompt window; "
                         + ("next source due now" if nxt == 0 else
                            f"next due in {int(nxt or 0)}s"))
        _show(a, out, *lines)
        return 0 if not out["errors"] else 1
    snap = briefing.show(app.cfg, app.st)
    src_rows = [{"source": s["name"], "kind": s["kind"],
                 "last ok": human_ts(s["last_ok"], app.cfg.tz)[:16]
                 if s["last_ok"] else "never",
                 "items": s["last_items"], "new": s["last_new"],
                 "error": trunc(s["last_error"], 60)} for s in snap["sources"]]
    item_rows = [{"age": f"{i['age_h']:.1f}h", "source": i["source"],
                  "title": trunc(i["title"], 70)} for i in snap["items"]]
    lines = [f"[briefing] enabled = {str(snap['enabled']).lower()}; refresh "
             f"every {int(snap['refresh_every_s'])}s, ttl "
             f"{int(snap['ttl_s'])}s, at most {snap['max_items']} item(s) / "
             f"{snap['max_chars']} chars per prompt",
             (f"next refresh in {int(snap['next_due_s'] or 0)}s"
              if snap["enabled"] else
              "collection is off: drafts are told there is no background"),
             fmt_table(src_rows) or "(no [[briefing.source]] configured)",
             fmt_table(item_rows) or "(no fresh item inside ttl_s)",
             "--- the prompt block drafts receive ---",
             snap["prompt"] or "(empty: briefing is off)"]
    _show(a, snap, *lines)
    return 0


def cmd_knowledge(app, a):
    """The durable notes: what this deployment keeps between rounds.

    Adding is an upsert by URL (the same page is one claim); listing hides
    superseded rows unless asked; compact merges same-claim groups and can
    drop old superseded history. Nothing here sends or fetches anything.
    """
    st = app.st
    if a.action == "add":
        try:
            out = knowledge.add(
                st, title=a.title, summary=a.summary, url=a.url, tag=a.tag,
                topic=a.topic, source=a.source, confidence=a.confidence)
        except ValueError as e:
            die(str(e), 1, reason="usage_argument")
        _show(a, out, f"knowledge #{out['id']} "
                      f"{'updated' if out['updated'] else 'added'}")
        return 0
    if a.action == "tag":
        ok = knowledge.set_tag(st, a.id, a.tag)
        _show(a, {"id": a.id, "tag": a.tag, "changed": ok},
              f"knowledge #{a.id} tag -> {a.tag!r}" if ok
              else f"no knowledge row #{a.id}")
        return 0 if ok else 1
    if a.action == "forget":
        try:
            n = knowledge.forget(st, kid=a.id, tag=a.tag,
                                 older_than_days=a.older_than_days)
        except ValueError as e:
            die(str(e), 1, reason="usage_argument")
        _show(a, {"forgotten": n}, f"forgot {n} row(s)")
        return 0
    if a.action == "compact":
        out = knowledge.compact(st, dry_run=bool(a.dry_run),
                                older_than_days=a.older_than_days)
        _show(a, out, f"merged {out['merged']} row(s) into {out['groups']} "
                      f"group(s); pruned {out['pruned']}"
                      + (" (dry run: nothing written)" if a.dry_run else ""))
        return 0
    if a.action == "show":
        row = knowledge.get(st, a.id)
        if not row:
            die(f"no knowledge row #{a.id}", 1, reason="precondition")
        _show(a, row,
              f"knowledge #{row['id']}  [{row['tag'] or '-'}] {row['title']}",
              f"  topic: {row['topic'] or '-'}   source: "
              f"{row['source'] or '-'}   confidence: {row['confidence']}",
              f"  url: {row['url'] or '-'}",
              f"  seen: {human_ts(row['first_seen_at'], app.cfg.tz)} .. "
              f"{human_ts(row['last_seen_at'], app.cfg.tz)}"
              + (f"   superseded by #{row['superseded_by']}"
                 if row["superseded_by"] else ""),
              f"  {row['summary'] or '(no summary)'}")
        return 0
    rs = knowledge.rows(st, tag=a.tag, topic=a.topic,
                        include_superseded=bool(a.all), limit=a.max)
    table = [{"id": r["id"], "tag": r["tag"], "topic": r["topic"],
              "title": trunc(r["title"], 50),
              "seen": human_ts(r["last_seen_at"], app.cfg.tz)[:16]}
             for r in rs]
    _show(a, {"rows": rs, "count": len(rs)},
          f"[knowledge] {len(rs)} row(s)"
          + (f" tag={a.tag!r}" if a.tag else "")
          + (f" topic={a.topic!r}" if a.topic else ""),
          fmt_table(table) or "(empty)")
    return 0


def cmd_research(app, a):
    """The shared research queue: ask, watch, run.

    `ask` writes an order for this deployment; `run` claims this deployment's
    orders one at a time (machine-wide gap, one search at a time) and stores
    what it finds in this deployment's own knowledge store; `list` is the
    management view over every deployment, because the queue file is shared.
    """
    act = a.action
    if act == "ask":
        try:
            out = research.ask(app.cfg, a.query, tag=a.tag, topic=a.topic)
        except research.ResearchError as e:
            die(str(e), 1, reason="precondition")
        _show(a, out, f"research order #{out['id']} queued in {out['path']}")
        return 0
    if act == "cancel":
        try:
            ok = research.cancel(app.cfg, a.id)
        except research.ResearchError as e:
            die(str(e), 1, reason="precondition")
        _show(a, {"id": a.id, "cancelled": ok},
              f"research order #{a.id} cancelled" if ok
              else f"#{a.id} is not a pending order of this deployment")
        return 0 if ok else 1
    if act == "show":
        row = research.get(a.id)
        if not row:
            die(f"no research order #{a.id}", 1, reason="precondition")
        _show(a, row, *[f"{k}: {row[k]}" for k in research.ORDER_KEYS])
        return 0
    if act == "run":
        out = research.run(app.cfg, app.st, max_orders=a.max)
        lines = [f"ran {len(out['orders'])} order(s)"
                 + (f"; stopped: {out['stopped']}" if out["stopped"] else "")]
        for o in out["orders"]:
            lines.append(
                f"  #{o['id']} {o['query']!r} -> {o['results_n']} result(s) "
                f"via {o['endpoint'] or '-'}"
                + ("" if o["ok"]
                   else f"  FAILED: {'; '.join(o['errors'])}"))
        _show(a, out, *lines)
        return 0
    out = research.orders(state=a.state, limit=a.max)
    table = [{"id": r["id"], "state": r["state"], "platform": r["platform"],
              "identity": r["identity"], "query": trunc(r["query"], 40),
              "results": r["results_n"], "error": trunc(r["error"], 40)}
             for r in out["orders"]]
    _show(a, out, f"[research] queue at {out['path']}"
          + (f"  PROBLEM: {out['problem']}" if out["problem"] else ""),
          fmt_table(table) or "(empty)")
    return 0


def cmd_campaign(app, a):
    """The shared campaign layer: join, read, move the phase.

    `new` writes a definition from the template and declares this
    deployment in it; `show` prints one definition with its phase and
    history (and lists what exists when nothing is declared); `status` is
    the machine-wide view over the shared db — each deployment's last post
    time and reference count; `phase` is the human-typed move that writes
    the phase history. The phase rides in the consent snapshot, so every
    deployment that declared it re-arms its dry run on its next round —
    the same path a persona or goal change takes (PLAN-army §3).
    """
    act = a.action
    if act == "new":
        try:
            cid = campaign.check_id(a.id)
        except campaign.CampaignError as e:
            die(str(e), 1, reason="usage_argument")
        target_dir = (Path(app.cfg.paths.repo) / "data" / "campaigns"
                      if a.repo else Path(app.cfg.paths.state) / "campaigns")
        target = target_dir / f"{cid}.toml"
        if target.exists():
            die(f"campaign definition {target} already exists", 1,
                reason="precondition")
        template = campaign.template_path(app.cfg)
        if not template.exists():
            die(f"campaign template not found ({template})", 1,
                reason="precondition")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(template.read_text(encoding="utf-8"),
                          encoding="utf-8")
        app.cfg.update_local("campaign", "id", cid)
        script = campaign.phase_script(app.cfg, cid)
        state = campaign.get_state(cid)
        phase = str((state or {}).get("phase") or "")
        if state is None:
            try:
                phase = campaign.set_phase(app.cfg, cid, script[0],
                                           note="campaign created")["phase"]
            except campaign.CampaignError as e:
                die(str(e), 1, reason="precondition")
        _show(a, {"id": cid, "definition": str(target),
                  "declared": "local.toml [campaign] id", "phase": phase,
                  "script": list(script)},
              f"campaign {cid!r} created: {target}",
              "this deployment declared in it ([campaign] id -> local.toml)",
              f"phase: {phase or '(not entered)'} — fill in the definition, "
              f"then `soc campaign phase ...` to move it")
        return 0
    if act == "show":
        cid = str(a.id or "").strip() or campaign.declared_id(app.cfg)
        rows = campaign.list_definitions(app.cfg)
        if not cid:
            table = [{"id": r["id"], "ticker": r["ticker"],
                      "thesis": trunc(r["thesis"], 40),
                      "problems": "; ".join(r["problems"])} for r in rows]
            _show(a, {"definitions": rows},
                  "campaign definitions this machine can see"
                  + (" (none declared: join one with `soc campaign new <id>`)"
                     if not rows else
                     " (none declared — `soc campaign show <id>` to read "
                     "one)"),
                  fmt_table(table) or "(empty)")
            return 0
        path, data, problems = campaign.resolve_definition(app.cfg, cid)
        if not path:
            die(f"no campaign definition {cid!r} (visible: "
                f"{', '.join(r['id'] for r in rows) or 'none'})", 1,
                reason="precondition")
        state = campaign.get_state(cid) or {}
        hist = campaign.history(cid)
        lines = [f"campaign {cid}: {path}"]
        if problems:
            lines.append(f"  BROKEN: {'; '.join(problems)}")
        lines.append(f"  ticker: {data.get('ticker') or '-'}   "
                     f"jurisdiction: {data.get('jurisdiction') or '-'}")
        lines.append(f"  thesis: "
                     f"{str(data.get('thesis') or '').strip()[:120]}")
        th = campaign.screen_thresholds(app.cfg, cid)
        lines.append(f"  screen: float [{th['min_float']:.3f}, "
                     f"{th['max_float']:.3f}]  turnover "
                     f">= {th['min_turnover']:.0f}"
                     + (f" <= {th['max_turnover']:.0f}"
                        if th["max_turnover"] > 0 else "")
                     + f"  price [{th['min_price']:.0f}, "
                     f"{th['max_price']:.0f}]  baseline "
                     f">= {th['min_baseline']:.0f}"
                     + (f" <= {th['max_baseline']:.0f}"
                        if th["max_baseline"] > 0 else " (ceiling: snapshot "
                        "max)"))
        phase = str(state.get("phase") or "")
        if phase:
            lines.append(f"  phase: {phase} since "
                         + human_ts(float(state.get("entered_at") or 0),
                                    app.cfg.tz)[:16])
        else:
            lines.append("  phase: (not entered — `soc campaign phase "
                         "<name>` to start)")
        for h in hist[:5]:
            lines.append(f"    {human_ts(h['entered_at'], app.cfg.tz)[:16]}"
                         f"  {h['phase']}  by {trunc(h['said_by'], 30)}"
                         + (f"  {h['note']}" if h["note"] else ""))
        _show(a, {"id": cid, "definition": data, "path": path,
                  "problems": problems, "state": state, "history": hist,
                  "screen_thresholds": th},
              *lines)
        return 0
    if act == "status":
        out = campaign.status()
        # M7.3 radar: the machine-wide per-container wind curves and the
        # per-campaign penetration are read-only additions to this view; the
        # phase and reference rows below are unchanged when there is nothing
        # to report.
        wind = campaign.wind_curves(app.cfg)
        out["wind"] = wind
        lines = [f"[campaign] shared state at {out['path']}"
                 + (f"  PROBLEM: {out['problem']}" if out["problem"] else "")]
        table = []
        for c in out["campaigns"]:
            last = max((float(d["last_post_at"] or 0)
                        for d in c["deployments"]), default=0.0)
            lines.append(
                f"  {c['id']}: phase {c['phase'] or '(not entered)'} since "
                f"{human_ts(c['entered_at'], app.cfg.tz)[:16]}, "
                f"{c['refs']} reference(s) from "
                f"{len(c['deployments'])} deployment(s)")
            for d in c["deployments"]:
                lines.append(
                    f"    {trunc(d['deployment'], 40)}"
                    f" [{d['platform'] or '-'}/{d['identity'] or '-'}]: "
                    f"{d['refs']} post(s), last "
                    f"{human_ts(d['last_post_at'], app.cfg.tz)[:16]}")
            pen = campaign.penetration(app.cfg, c["id"])
            c["penetration"] = pen
            if pen["baseline"] > 0:
                lines.append(
                    f"    penetration: {pen['posts']} post(s) vs baseline "
                    f"{pen['baseline']:.0f}/day = {pen['ratio'] * 100:.1f}% "
                    f"({'tipping' if pen['tipping'] else 'below'} critical "
                    f"{pen['critical'] * 100:.0f}%)")
            else:
                lines.append(
                    f"    penetration: {pen['posts']} post(s); baseline not "
                    f"declared, so no ratio (set [penetration] baseline)")
            table.append({"campaign": c["id"], "phase": c["phase"] or "-",
                          "refs": c["refs"],
                          "deployments": len(c["deployments"]),
                          "last_post": (human_ts(last, app.cfg.tz)[:16]
                                        if last else "-")})
        if wind["containers"]:
            lines.append("  wind curves (sentiment per container, -1..1):")
            for w in wind["containers"][:20]:
                name = w["container"] or "(unknown container)"
                lines.append(
                    f"    {trunc(name, 40)}: mean {w['mean']:+.2f} over "
                    f"{w['n']} sample(s), range "
                    f"{w['min']:+.2f}..{w['max']:+.2f}")
        for prob in wind["problems"][:5]:
            lines.append(f"    note: {prob}")
        _show(a, out, *lines, fmt_table(table) or "(no campaign has entered)")
        return 0
    if act == "screen":
        cid = campaign.declared_id(app.cfg)
        if not cid:
            die("this deployment declares no campaign: set [campaign] id or "
                "run `soc campaign new <id>`", 1, reason="precondition")
        out = campaign.screen_candidates(app.cfg, cid)
        lines = [f"[campaign] screening {cid} from {out['journal']}"]
        if out["problem"]:
            lines.append(f"  PROBLEM: {out['problem']}")
        for s in out["skipped"][:10]:
            lines.append(f"  skipped {s['ticker'] or '?'}: {s['why']}")
        table = [{"ticker": c["ticker"], "name": trunc(c["name"], 20),
                  "price": c["price"], "float": round(c["float_ratio"], 3),
                  "easy_move": c["easy_move"], "quiet": c["quiet"],
                  "leverage": c["leverage"]} for c in out["candidates"]]
        _show(a, out, *lines,
              fmt_table(table) or "(no candidate passes the screen)")
        return 0
    if act == "effect":
        cid = campaign.declared_id(app.cfg)
        if not cid:
            die("this deployment declares no campaign: set [campaign] id or "
                "run `soc campaign new <id>`", 1, reason="precondition")
        out = campaign.effect(app.cfg, cid)
        lines = [f"[campaign] effect for {cid}: {out['posts']} reference(s), "
                 f"windows {' '.join(out['windows'])} days"
                 + (" + " + " ".join(out["minute_windows"])
                    if out["groups"] else "")]
        for prob in out["problems"]:
            lines.append(f"  PROBLEM: {prob}")
        for note in out["notes"][:5]:
            lines.append(f"  note: {note}")
        table = []
        for g in out["groups"]:
            row = {"angle": g["angle"] or "-", "variant": g["variant"],
                   "posts": g["posts"]}
            for w in out["windows"]:
                cell = g["lift"].get(w) or {}
                row[w] = (f"{cell['mean_pct']:+.1f}%"
                          if cell.get("mean_pct") is not None
                          else f"n/a ({cell.get('n', 0)})")
            s = g["sentiment"]
            row["sent"] = (f"{s['mean']:+.2f} ({s['n']})" if s["n"] else "-")
            table.append(row)
        poll = campaign.pollution(app.cfg, cid)
        if poll["pairs"]:
            lines.append("  template signature: the matrix is sounding like "
                         "one voice")
            for pr in poll["pairs"][:5]:
                lines.append(f"    {trunc(pr['a'], 26)} ~ "
                             f"{trunc(pr['b'], 26)}: similarity "
                             f"{pr['sim']:.2f} > {poll['max_sim']:.2f}")
        elif poll["posts_compared"] >= 2:
            lines.append("  template signature: no pair over "
                         f"{poll['max_sim']:.2f} among "
                         f"{poll['posts_compared']} recent post(s)")
        if poll["share_over"]:
            lines.append(f"  bot share: {poll['share'] * 100:.0f}% of the "
                         f"baseline discussion, over the ceiling "
                         f"{poll['max_share'] * 100:.0f}%")
        _show(a, out, *lines,
               fmt_table(table) or "(no posts recorded under this campaign)")
        return 0
    if act == "matrix":
        try:
            out = campaign.matrix(app.cfg, personas=a.personas,
                                  platform=a.platform, days=a.days,
                                  out=a.out or None)
        except campaign.CampaignError as e:
            die(str(e), 1, reason="precondition")
        lines = [f"[campaign] matrix for {out['campaign']}: "
                 f"{len(out['slots'])} deployment folder(s) under "
                 f"{out['out']}, creation dates staggered over "
                 f"{out['days']} day(s), caps totalling {out['cap_total']}"
                 + (f" of the machine's day cap {out['soft_cap']}"
                    if out["soft_cap"] is not None else
                    " (no machine day cap declared)")]
        for note in out["notes"]:
            lines.append(f"  note: {note}")
        table = [{"slot": s["slot"], "tier": s["tier"],
                  "created": s["created"], "ramp": s["ramp"],
                  "daily_cap": ("-" if s["daily_cap"] is None
                                else s["daily_cap"]),
                  "hours": s["active_hours"],
                  "state": "kept" if s["kept"] else "written"}
                 for s in out["slots"]]
        _show(a, out, *lines, fmt_table(table))
        return 0
    cid = campaign.declared_id(app.cfg)
    if not cid:
        die("this deployment declares no campaign: set [campaign] id or "
            "run `soc campaign new <id>`", 1, reason="precondition")
    try:
        out = campaign.set_phase(app.cfg, cid, a.name, note=a.note)
    except campaign.CampaignError as e:
        die(str(e), 1, reason="usage_argument")
    _show(a, out,
          f"campaign {cid!r}: {out['before'] or '(none)'} -> {out['phase']}",
          "every deployment that declared it re-arms its dry run on its next "
          "round (the phase rides in the consent snapshot, like persona)")
    return 0


def cmd_config(app, a):
    """Read, change, and explain the settings — with the registry checking
    the spelling and the type."""
    cfg = app.cfg
    action = a.action
    if action == "show":
        if a.key:
            section, key = knobs.find_path(a.key)
            return _config_one(app, a, section, key)
        rows = []
        for path in sorted(knobs.key_path(s, k)
                           for s, k in knobs.guarded_keys()):
            section, key = knobs.find_path(path)
            entry = knobs.describe(section, key)
            value = knobs.current(cfg, section, key)
            rows.append({"key": path, "value": _brief(value),
                         "default": _brief(entry["default"]),
                         "from": knobs.layer(cfg, section, key),
                         "guarded": True})
        for section, key in sorted(
                (s, k) for s, k in _all_documented()
                if not knobs.is_guarded(s, k)):
            entry = knobs.describe(section, key)
            rows.append({"key": knobs.key_path(section, key),
                         "value": _brief(knobs.current(cfg, section, key)),
                         "default": _brief(entry["default"]),
                         "from": knobs.layer(cfg, section, key),
                         "guarded": False})
        changed = [r for r in rows if r["from"] != "default"]
        guarded = [r for r in rows if r["guarded"]]
        by_verb = [r for r in rows if r["from"] == "local.toml"]
        # `guarded` used to be a copy of the whole list, which told an agent
        # that every setting needed a fresh agreement; and "written down" made
        # 58 lines in the shipped file sound like 58 decisions somebody made.
        # Both counts are useful once they name who wrote them.
        shown = [{**r, "guarded": "*" if r["guarded"] else ""} for r in rows]
        _show(a, {"guarded": guarded, "all": rows,
                  "set_by_verbs": by_verb,
                  "stated_in_config_toml": [r for r in changed
                                             if r["from"] == "config.toml"],
                  "at_builtin_default": [r for r in rows
                                         if r["from"] == "default"],
                  "count": len(rows), "guarded_count": len(guarded),
                  "local_layer": str(cfg.paths.local_config),
                  "main_layer": str(cfg.paths.config)},
              f"{len(rows)} settings: {len(by_verb)} set by a verb, "
              f"{len(changed) - len(by_verb)} stated in config.toml, "
              f"{len(rows) - len(changed)} left at the built-in default; "
              f"{len(guarded)} (*) need your agreement when they change",
              f"main: {cfg.paths.config}",
              f"local: {cfg.paths.local_config} "
              f"({'exists' if cfg.raw_local else 'not written yet'}); it "
              f"overrides the main file key by key",
              fmt_table(shown),
              "* = changing it puts the queue on hold until `@PROG@ consent show` "
              "is read and `@PROG@ consent grant` is run", "one key in detail:  "
              "@PROG@ config explain <key>")
        return 0
    if action == "set":
        try:
            section, key = knobs.find_path(a.key)
            value = knobs.coerce(cfg, section, key, a.value)
        except ValueError as e:
            die(str(e), 1)
        before = knobs.current(cfg, section, key)
        entry = knobs.describe(section, key)
        written = cfg.update_local(section, key, value)
        _show(a, {"set": knobs.key_path(section, key), "before": before,
                  "after": value, "written": written, "guarded": entry["guarded"],
                  "why": entry["why"],
                  "next": ("@PROG@ consent grant" if entry["guarded"] else "")},
              f"{knobs.key_path(section, key)}: {_brief(before)} -> "
              f"{_brief(value)}",
              f"  written to {written['path']}",
              f"  what it does: {entry['why'][:150]}",
              "  GUARDED: this changes what gets sent, or when, or who may be "
              "touched — sends stop until you are shown the difference and "
              "agree again (`@PROG@ consent show`)"
              if entry["guarded"] else
              "  not guarded: this does not decide what gets sent, so it does "
              "not need a fresh agreement")
        return 0
    if action == "unset":
        try:
            section, key = knobs.find_path(a.key)
        except ValueError as e:
            die(str(e), 1)
        path = knobs.key_path(section, key)
        gone = cfg.unset_local(section, key)
        if not gone:
            die(f"nothing to unset: [local.toml] has no {path} — the value you "
                f"see comes from {knobs.source_path(cfg, section, key)}", 1,
                reason="not_found")
        # The file has changed, so the answer to "where does this value come
        # from now?" has to be read from the file, not from the settings this
        # process loaded before the edit. Reporting it from the stale snapshot
        # made `facebook config unset` claim the value still came from local.toml
        # and quote the number it had just deleted.
        fresh = cfg.reload()
        _show(a, {"unset": path,
                  "removed": gone["removed"],
                  "now_from": knobs.layer(fresh, section, key),
                  "now_value": knobs.current(fresh, section, key),
                  "written_in": knobs.source_path(fresh, section, key)},
              f"removed {path} from the local layer ({gone['path']}); it now "
              f"comes from {knobs.layer(fresh, section, key)} = "
              f"{_brief(knobs.current(fresh, section, key))}")
        return 0
    if action == "explain":
        try:
            section, key = knobs.find_path(a.key)
        except ValueError as e:
            die(str(e), 1)
        return _config_one(app, a, section, key)
    if action == "diff":
        rows = []
        for section, key in _all_documented():
            path = knobs.key_path(section, key)
            entry = knobs.describe(section, key)
            value = knobs.current(cfg, section, key)
            default = entry["default"]
            # "Differs from what facebook ships" used to mean "this key appears in a
            # file", which listed `identity = personal-1` against the default
            # `personal-1` as if it were a change. A setting differs only if the
            # value in use differs; which file put it there is a separate fact,
            # and the one an operator acts on.
            if value == default:
                continue
            source = knobs.layer(cfg, section, key)
            rows.append({"key": path, "value": _brief(value),
                         "default": _brief(default),
                         "set_by": "a verb" if source == "local.toml" else
                         ("config.toml" if source == "config.toml"
                          else "STALE DEFAULT"),   # the registry default is
                         # describing a value no file states: knobs.py and the
                         # built-in tables have drifted, which is a bug worth
                         # seeing rather than hiding
                         "guarded": "guarded" if entry["guarded"] else ""})
        by_verb = [r for r in rows if r["set_by"] == "a verb"]
        _show(a, {"changed": rows, "count": len(rows), "set_by_verb": by_verb,
                  "consent_pending": consent.state_of(cfg, app.st)["pending"]},
              f"{len(rows)} setting(s) in use differ from the defaults tool was "
              f"built with; {len(by_verb)} of them were set by a verb "
              f"(config/local.toml):",
              fmt_table(rows) or "(nothing differs from the built-in defaults)",
              "compare against what a person agreed to: `@PROG@ consent show`")
        return 0
    die(f"unknown config action {action}", 1, reason="usage_argument")


def _all_documented():
    """Every knob the registry documents, for `config show` and its friends.

    This used to be a hand-written tuple of section names, which is the same
    failure ③ found four times over and wrote a one-line anti-drift comment for:
    the section missing from a derived list is always the one being added. Two
    sections were missing here — `[platform]` (added in ③) and `[output]` (added
    in ⑤) — so `facebook config show`, the verb whose whole job is "every knob with its
    value, its default and where that value comes from", could not see which
    platform a deployment talks to or which accent it answers in. An operator who
    wanted either fact had to already know the key name and `explain` it, which is
    the opposite of what a listing verb is for. `tests/test_core_result.py` now
    walks every documented key through every door rather than trusting the list to
    be kept up to date by hand.
    """
    out = []
    for section in sorted(set(knobs.TABLE) | set(knobs.pack_sections())):
        # ⑥: `pack_sections()` is the active pack's own section (`[ptt]`,
        # `[fake]`). Without it, the listing verb whose whole job is "every knob
        # with its value, its default and where that value comes from" would keep
        # being unable to see a knob just because the core has never heard of it —
        # the exact bug ⑤ wrote down for `[platform]` and `[output]`, two sections
        # that were both real, both documented, and invisible here.
        for key in knobs.allowed(section):
            if knobs.describe(section, key):
                out.append((section, key))
    return out


def _config_one(app, a, section, key):
    cfg = app.cfg
    entry = knobs.describe(section, key) or {}
    path = knobs.key_path(section, key)
    value = knobs.current(cfg, section, key)
    effective = value
    extra = {}
    if section in ("read", "write") and key != "no_send":
        effective = (cfg.read_provider(key) if section == "read"
                     else cfg.write_provider(key))
        extra["inherits"] = ("" if (cfg.read.get(key) or cfg.write.get(key))
                             else "the value is empty, so the effective "
                                  "provider is inherited (see the fallback in "
                                  "Config.write_provider)")
    payload = {"key": path, "section": section, "value": value,
               "effective": effective, "default": entry.get("default"),
               "type": entry.get("type"), "unit": entry.get("unit"),
               "guarded": entry.get("guarded"), "why": entry.get("why"),
               "readers": entry.get("readers"), "layer": knobs.layer(cfg, section, key),
               "written_in": knobs.source_path(cfg, section, key),
               "set_command": f"@PROG@ config set {path} <value>",
               "choices": entry.get("choices") or []}
    payload.update(extra)
    _show(a, payload,
          path,
          f"  what it does   : {entry.get('why', '')}",
          f"  current        : {_brief(value)}"
          + (f"   (effective: {_brief(effective)})"
             if str(effective) != str(value) else ""),
          f"  factory default: {_brief(entry.get('default'))}"
          + (f"   ({entry.get('unit')})" if entry.get("unit")
             else f"   type: {entry.get('type')}"),
          f"  where it came from: {payload['layer']} ({payload['written_in']})",
          f"  which code reads it: {entry.get('readers')}",
          "  needs your agreement when it changes: YES — `@PROG@ consent show` "
          "will list it as a guarded change" if entry.get("guarded")
          else "  needs your agreement when it changes: no",
          f"  to change it: {payload['set_command']}"
          + (f"   (choices: {', '.join(map(str, payload['choices']))})"
             if payload["choices"] else ""),
          *(["  WARNING: this knob is documented as NOT WIRED: changing it "
             "changes nothing today"] if "NOT WIRED" in str(entry.get("why"))
            else []))
    return 0


def _brief(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict):
        return "{" + ", ".join(sorted(f"{k}={_brief(v)}"
                                      for k, v in value.items())) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_brief(v) for v in value[:6]) + (
            f" +{len(value) - 6}" if len(value) > 6 else "") + "]"
    text = str(value)
    return text if len(text) <= 70 else text[:67] + "..."


# ------------------------------------------------------------------ consent
def cmd_consent(app, a):
    """What a person agreed to, and what has changed since."""
    cfg, st = app.cfg, app.st
    action = a.action
    if action == "show":
        snap = consent.snapshot(cfg, st)
        state = consent.state_of(cfg, st, snap=snap)
        changed = state.get("changed") or []
        # Whoever is being asked to agree should be told what has already
        # happened under these settings: a deployment that has never sent and
        # one that has been sending for a month are different decisions, and
        # the screen used to read the same in both cases.
        tr = consent.track_record(cfg, st)
        said = consent.track_sentence(cfg, st, tr)
        lines = []
        if not state["granted"]:
            lines += [
                "NO CONSENT ON RECORD — this deployment rehearses: it patrols, "
                "drafts, gates, queues and paces, but nothing is "
                f"{packs.nouns()['send_past']}.",
                "",
                f"It would act on {len(snap.get('state.scope') or [])} "
                f"container(s), as persona "
                f"{snap.get('state.persona') or '(none)'}:",
                f"What has happened so far: {said}",
            ]
            for c in (snap.get("state.scope") or [])[:8]:
                lines.append(f"  {c['key']}  risk={c['risk']} "
                             f"{'enabled' if c['enabled'] else 'paused'}")
            lines += _guarded_lines(snap)
            lines.append("")
            lines.append("agree to exactly this:  @PROG@ consent grant   "
                         "(or `@PROG@ consent grant --note \"why you agreed\"`)")
        elif not changed:
            lines += [f"in force: agreed {human_ts(state['granted_at'], cfg.tz)}"
                      f" on day {state['granted_day']} "
                      f"(fingerprint {state['hash']})",
                      f"  how    : {state['how']}",
                      f"  note   : {state['note'] or '(none)'}",
                      "  settings still match what was agreed: sends are "
                      "allowed",
                      f"  so far  : {said}",
                      f"  {state['why']}"]
        else:
            guarded = [c for c in changed if c["guarded"]]
            lines += [
                f"settings changed since the agreement of "
                f"{human_ts(state['granted_at'], cfg.tz)} "
                f"({state['hash']})",
                f"  {state['why']}",
                f"  {'DRY RUN: sends are held' if state['dry_run'] else 'sends continue'}",
                f"  so far  : {said}",
                "",
                *consent.format_changes(changed),
                "",
                "agree to the new state:  @PROG@ consent grant --note \"what you "
                "changed and why\"" if state["dry_run"] else
                "no further action needed (`@PROG@ consent grant` will also "
                "re-baseline the fingerprint)"]
        _show(a, {**state, "changed": changed, "snapshot": snap,
                  "track_record": tr}, *lines)
        return 0
    if action == "grant":
        got = consent.grant(cfg, st, note=a.note or "", how=a.how or "cli")
        snap = consent.snapshot(cfg, st)
        lines = [f"agreed: fingerprint {got['hash']} "
                 f"({got['items']} settings, {len(snap.get('state.scope') or [])} "
                 f"container(s))",
                 f"  note: {got['note'] or '(none)'}",
                 f"  ledger: {cfg.paths.consent_log}"]
        if got["changed"]:
            lines += ["", "what this changes relative to the previous "
                          "agreement:", *consent.format_changes(got["changed"])]
        lines += ["", "dry run is now off unless [write] no_send is set; "
                      "`@PROG@ status` shows dry_run_reasons"]
        _show(a, got, *lines)
        return 0
    if action == "revoke":
        prior = consent.revoke(cfg, st, note=a.note or "")
        if not prior:
            die("there was no agreement to withdraw (this deployment was "
                "already rehearsing)", 1)
        _show(a, {"revoked": True, "was": prior.get("hash"),
                  "granted_at": prior.get("granted_at")},
              f"agreement {prior.get('hash')} withdrawn: this deployment goes "
              f"back to rehearsing (it patrols, drafts and queues, and sends "
              f"nothing)")
        return 0
    if action == "history":
        rows = consent.history(cfg, st, limit=a.limit)
        _show(a, {"history": rows, "count": len(rows),
                  "ledger": str(cfg.paths.consent_log)},
              *[f"{human_ts(r.get('ts') or 0, cfg.tz)[:16]}  "
                f"{r.get('event', '?')}  {r.get('hash', '')}  "
                f"{trunc(r.get('note') or '', 40)}"
                + (f"\n      changed: {'; '.join((r.get('changed') or [])[:4])}"
                   if r.get("changed") else "")
                for r in rows] or ["(no agreements recorded yet)"])
        return 0
    die(f"unknown consent action {action}", 1, reason="usage_argument")


def _guarded_lines(snap):
    rows = []
    for path in sorted(snap):
        if path.startswith(("state.", "kind.", "account.")):
            continue
        section, _, key = path.partition(".")
        entry = knobs.describe(section, key)
        if not entry or not entry["guarded"]:
            continue
        rows.append(f"  {path:34} = {_brief(snap[path])}")
    return (["", "what it would do under these settings:"] + rows[:28]
            + ([f"  ... {len(rows) - 28} more guarded settings (@PROG@ config "
                f"show)"] if len(rows) > 28 else []))


# ------------------------------------------------------------------ onboard
def cmd_onboard(app, a):
    """Turn the answers an agent collected into a working deployment, in one
    idempotent call, then say what is still missing."""
    cfg, st = app.cfg, app.st
    did, skipped = [], []

    for url in (a.url or []):
        existing = [c for c in st.containers(enabled_only=False)
                    if (c["url"] or "").rstrip("/") == url.rstrip("/")]
        if existing:
            skipped.append(f"scope already has {url}")
            continue
        st.add_container(url, kind=a.kind or "", membership="joined",
                         risk=a.risk or "normal", note=a.note or "")
        did.append(f"scope: added {url}")
    if a.persona:
        from . import persona
        try:
            # persona.use() is the one path that validates the file, records
            # which identity it belongs to, and clears the stale goal, so
            # onboard goes through it instead of poking the kv row itself
            persona.use(cfg, st, a.persona)
            did.append(f"persona: active {a.persona} (switching clears the old "
                       f"goal, which --goal sets next)")
        except (SystemExit, ValueError, KeyError) as e:
            die(f"persona {a.persona!r}: {e}", 1)
    if a.goal:
        from . import persona
        persona.set_goal(st, a.goal)
        did.append(f"goal: {trunc(a.goal, 60)}")
    for spec in (a.set or []):
        key, sep, value = str(spec).partition("=")
        if not sep:
            die(f"--set wants key=value, got {spec!r}", 1,
                reason="usage_argument")
        try:
            section, name = knobs.find_path(key.strip())
            typed = knobs.coerce(cfg, section, name, value.strip())
        except ValueError as e:
            die(str(e), 1)
        cfg.update_local(section, name, typed)
        did.append(f"config: {knobs.key_path(section, name)} = {_brief(typed)}")
    # `--retention` defaults to an empty string, and an empty string is "do not
    # touch the retention knobs", not "one malformed entry": the first version
    # ran the loop over [""] and died, so every onboard call that omitted the
    # flag failed, which is most of them.
    if a.retention:
        for part in str(a.retention).split(","):
            key, sep, value = part.partition("=")
            if not sep:
                die("--retention wants events_days=30,audit_days=60", 1,
                    reason="usage_argument")
            path = f"retention.{key.strip()}"
            try:
                section, name = knobs.find_path(path)
                typed = knobs.coerce(cfg, section, name, value.strip())
            except ValueError as e:
                die(str(e), 1)
            cfg.update_local(section, name, typed)
            did.append(f"retention: {name} = {_brief(typed)}")
    if a.dry_run:
        cfg.update_local("write", "no_send", True)
        did.append("dry run: ON (nothing will be "
                   f"{packs.nouns()['send_past']})")
    if a.live:
        cfg.unset_local("write", "no_send")
        did.append("dry run: turned off at the config layer")

    # the ledger has to be written last: it hashes the settings, the scope,
    # the persona and the goal, so granting before applying the other answers
    # would record an agreement to a deployment that no longer exists
    fresh = load_config(str(cfg.paths.config),
                         state=str(cfg.paths.state),
                         data=str(cfg.paths.data))
    if a.consent:
        got = consent.grant(fresh, st, note=a.consent, how="onboard")
        did.append(f"consent: agreed, fingerprint {got['hash']}")
    if a.prune:
        got = upkeep.prune(fresh, st, why="onboard")
        did.append(f"upkeep: cleared {got['cleared_payloads']} payload(s), "
                   f"dropped {got['deleted_drafts']} draft(s)")

    rep = doctor.run(fresh, st)
    # doctor has already turned each red light into one line carrying the
    # command that clears it; the punch list is its output, not a second copy
    # of the same pattern list here, which is how the two would drift.
    asks = list(rep.get("asks") or [])
    payload = {"applied": did, "skipped": skipped, "doctor_ok": rep["ok"],
               "problems": rep["problems"], "warnings": rep["warnings"],
               "asks": asks,
               "next": asks[:1] or ["@PROG@ step --json"]}
    _show(a, payload,
          *([f"{line}" for line in did] or ["(nothing to apply — all of it "
                                            "was already set)"]),
          *([f"  already there: {s}" for s in skipped] if skipped else []),
          "",
          f"doctor: {'ready' if rep['ok'] else 'not ready yet'} "
          f"({len(rep['problems'])} problem(s), {len(rep['warnings'])} "
          f"warning(s))",
          *([] if rep["ok"] else [f"  {p}" for p in rep["problems"][:8]]),
          "",
          *(["still needs you:"] + [f"  {i + 1}. {ask}" for i, ask in
                                    enumerate(asks)] if asks
             else ["nothing else is waiting: `@PROG@ step --json` runs the first "
                   "round"]))
    return 0 if rep["ok"] else 1





# ------------------------------------------------------------------ registry
def register(sub, common):
    """Add the data/inspection verbs to the top-level subparser."""
    def v(name, fn, help_txt, *flags):
        # the same flag shapes soc.core.verbs_setup accepts: ("--flag", {spec}),
        # (("--flag", {spec}),), (("name", {spec}),) and a bare "name".
        # Copying the proven normaliser beats inventing a near-miss of one:
        # a bare positional tuple would otherwise land in **flag[-1].
        p = sub.add_parser(name, parents=[common], help=help_txt)
        for flag in flags:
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

    v("find", cmd_find, "search what was scraped, drafted and sent (one query "
      "across events, drafts and the wire record)",
      (("needle", {"nargs": "?", "default": "", "help": "text, author or url "
                                                        "fragment; omit to "
                                                        "list recent"}),),
      (("--kind", {"default": "", "help": "post | comment | reply_to_self | "
                                          "notification | person"}),),
      (("--container", {"default": "", "help": "container key, e.g. "
                                               "groups/1234 (see @PROG@ scope "
                                               "list)"}),),
      (("--author", {"default": ""}),),
      (("--since", {"default": "", "help": "7d / 36h / 45m / a date / 3 天前"}),),
      (("--source", {"default": "all", "help": "all | event | draft | send "
                                               "(comma list allowed)"}),),
      (("--limit", {"type": int, "default": 50}),))

    v("log", cmd_log, "query the append-only streams (sends, work orders, "
      "agreements) instead of grepping them",
      (("--event", {"default": "", "help": "exact event name; `@PROG@ log "
                                           "--events` lists the names"}),),
      (("--events", {"action": "store_true", "help": "print the event "
                                                     "vocabulary with counts "
                                                     "and stop"}),),
      (("--stream", {"default": "audit", "choices": ("audit", "work",
                                                     "consent", "all")}),),
      (("--since", {"default": ""}),), (("--until", {"default": ""}),),
      (("--grep", {"default": "", "help": "substring anywhere in the record"}),),
      (("--id", {"default": "", "help": "match an id in any id field"}),),
      (("--fields", {"default": "", "help": "comma list: only these fields in "
                                            "the human view"}),),
      (("--limit", {"type": int, "default": 200}),))

    dp = sub.add_parser("db", parents=[common], help="the one database: size, "
                        "rows, backup, retention pruning, guarded read-only "
                        "SQL")
    dsub = dp.add_subparsers(dest="action", required=True)

    def nsub(base, name, *a, **kw):
        return base.add_parser(name, parents=[common], *a, **kw)

    nsub(dsub, "tables", help="row counts, size, oldest data, and what a "
                              "prune would cost")
    p = nsub(dsub, "prune", help="apply [retention]: clear old raw payloads, "
                                 "drop settled drafts, trim the logs")
    p.add_argument("--dry-run", dest="dry_run", action="store_true",
                   help="show the bill, change nothing")
    p.add_argument("--events-days", dest="events_days", type=int,
                   help="override retention.events_days for this run")
    p.add_argument("--drafts-days", dest="drafts_days", type=int,
                   help="override retention.drafts_days for this run")
    p.add_argument("--audit-days", dest="audit_days", type=int,
                   help="override retention.audit_days for this run")
    p.add_argument("--vacuum", action="store_true", help="hand the freed pages "
                                                         "back to the "
                                                         "filesystem")
    nsub(dsub, "vacuum", help="rewrite the database file (do it after a big "
                              "prune)")
    p = nsub(dsub, "backup", help="a consistent copy of the database")
    p.add_argument("dest")
    p = nsub(dsub, "sql", help="one read-only statement (SELECT / WITH / "
                               "PRAGMA); writes go through the verbs, which "
                               "know the invariants")
    p.add_argument("query", nargs="+")
    dp.set_defaults(func=cmd_db)

    bp = sub.add_parser("briefing", parents=[common],
                        help="the scheduled background drafts read: sources, "
                             "freshness, items and the exact prompt block")
    bsub = bp.add_subparsers(dest="action", required=True)
    nsub(bsub, "show", help="sources, freshness, items and the prompt block "
                            "a drafting model will see")
    p = nsub(bsub, "refresh", help="fetch every due source now (one plain GET "
                                   "each; failures are reported per source)")
    p.add_argument("--all", action="store_true",
                   help="ignore refresh_every_s and fetch every enabled source")
    bp.set_defaults(func=cmd_briefing)

    kp = sub.add_parser("knowledge", parents=[common],
                        help="durable tagged notes kept between rounds: add, "
                             "list, show, tag, compact, forget")
    ksub = kp.add_subparsers(dest="action", required=True)
    p = nsub(ksub, "add", help="add one note; a non-empty URL updates the row "
                              "that already owns it")
    p.add_argument("--title", default="")
    p.add_argument("--summary", default="")
    p.add_argument("--url", default="")
    p.add_argument("--tag", default="")
    p.add_argument("--topic", default="")
    p.add_argument("--source", default="")
    p.add_argument("--confidence", type=float, default=0.0)
    p = nsub(ksub, "list", help="the notes, newest first")
    p.add_argument("--tag", default="")
    p.add_argument("--topic", default="")
    p.add_argument("--all", action="store_true", help="include superseded rows")
    p.add_argument("--max", type=int, default=100)
    p = nsub(ksub, "show", help="one note in full")
    p.add_argument("id", type=int)
    p = nsub(ksub, "tag", help="change one note's classification")
    p.add_argument("id", type=int)
    p.add_argument("tag")
    p = nsub(ksub, "compact", help="merge same-claim rows; optionally drop old "
                                  "superseded history")
    p.add_argument("--dry-run", dest="dry_run", action="store_true")
    p.add_argument("--older-than-days", dest="older_than_days", type=int,
                   default=0, help="also forget superseded rows older than this")
    p = nsub(ksub, "forget", help="delete by id, tag or age (never by accident)")
    p.add_argument("id", type=int, nargs="?", default=0)
    p.add_argument("--tag", default="")
    p.add_argument("--older-than-days", dest="older_than_days", type=int,
                   default=0)
    kp.set_defaults(func=cmd_knowledge)

    rp = sub.add_parser("research", parents=[common],
                        help="the shared research queue: one search at a time "
                             "across deployments, results into this one's "
                             "knowledge store")
    rsub = rp.add_subparsers(dest="action", required=True)
    p = nsub(rsub, "ask", help="queue one question for this deployment")
    p.add_argument("query")
    p.add_argument("--tag", default="", help="classification the results get")
    p.add_argument("--topic", default="", help="what the results are about")
    p = nsub(rsub, "list", help="the whole machine's queue (a management view)")
    p.add_argument("--queue-state", dest="state", default="",
                   help="pending / running / done / failed")
    p.add_argument("--max", type=int, default=50)
    p = nsub(rsub, "show", help="one order")
    p.add_argument("id", type=int)
    p = nsub(rsub, "run", help="claim this deployment's orders (machine-wide "
                               "gap) and search with the declared endpoints")
    p.add_argument("--max", type=int, default=3)
    p = nsub(rsub, "cancel", help="drop one of this deployment's pending "
                                  "orders")
    p.add_argument("id", type=int)
    rp.set_defaults(func=cmd_research)

    mp = sub.add_parser("campaign", parents=[common],
                        help="the shared campaign layer: one narrative across "
                             "N deployments — definitions in data/campaigns/, "
                             "phase and post references in the shared "
                             "campaign db")
    msub = mp.add_subparsers(dest="action", required=True)
    p = nsub(msub, "new", help="create a campaign definition from the "
                               "template and declare this deployment in it")
    p.add_argument("id")
    p.add_argument("--repo", action="store_true",
                   help="write the definition into the repo's data/campaigns "
                        "instead of this deployment's state/campaigns")
    p = nsub(msub, "show", help="one definition with its phase and history "
                                "(no id: what this deployment declares, or "
                                "what exists)")
    p.add_argument("id", nargs="?", default="")
    p = nsub(msub, "status", help="machine-wide: each campaign's phase and "
                                  "each deployment's last post time and "
                                  "reference count")
    p = nsub(msub, "phase", help="move the campaign to a phase (human-typed; "
                                 "deployments re-arm dry run next round)")
    p.add_argument("name", help="one of the campaign's script phases")
    p.add_argument("--note", default="", help="why, in your words (goes into "
                                              "the phase history)")
    p = nsub(msub, "screen", help="deterministic screener over the declared "
                                  "price/volume journal: candidates ranked by "
                                  "leverage (easy_move x quiet)")
    p = nsub(msub, "effect", help="attribution table: post references x "
                                  "price history x sentiment series, per "
                                  "angle/variant, over +0/+1/+5/+20-day "
                                  "windows (plus 5/30/60-minute windows when "
                                  "the journal history carries timestamps)")
    p = nsub(msub, "matrix", help="generate N deployment folders from this "
                                  "campaign's definition: persona tier, "
                                  "staggered active_hours and caps, staggered "
                                  "creation dates (the trust ladder)")
    p.add_argument("--personas", type=int, default=1,
                   help="how many deployment folders to generate")
    p.add_argument("--platform", default="",
                   help="platform id of the generated deployments "
                        "(default: this deployment's own)")
    p.add_argument("--days", type=int, default=7,
                   help="spread the creation dates over this many days: "
                        "staggering is the point, a narrow registration "
                        "window is itself a tell")
    p.add_argument("--out", default="",
                   help="where the folders go "
                        "(default: this repo's matrix/ folder)")
    mp.set_defaults(func=cmd_campaign)

    cp = sub.add_parser("config", parents=[common], help="read, change and "
                        "explain settings through the knob registry "
                        "(spelling and type checked)")
    csub = cp.add_subparsers(dest="action", required=True)
    p = nsub(csub, "show", help="every knob with its value, its default and "
                                "which file it came from")
    p.add_argument("key", nargs="?", default="")
    nsub(csub, "explain", help="one knob in detail: what it does, who reads "
                               "it, whether it needs your agreement").add_argument(
        "key")
    p = nsub(csub, "set", help="write one key into config/local.toml")
    p.add_argument("key")
    p.add_argument("value")
    p = nsub(csub, "unset", help="drop a key from local.toml so the value "
                                 "falls back to config.toml")
    p.add_argument("key")
    nsub(csub, "diff", help="what this deployment changed relative to what "
                            "@PROG@ ships")
    cp.set_defaults(func=cmd_config)

    sp2 = sub.add_parser("consent", parents=[common], help="the agreement that "
                         "lets anything be sent: what is in force, what "
                         "changed, and the paper trail")
    ssub2 = sp2.add_subparsers(dest="action", required=True)
    nsub(ssub2, "show", help="print what is in force, and the guarded "
                             "differences if the settings moved")
    p = nsub(ssub2, "grant", help="agree to the settings as they are right now")
    p.add_argument("--note", default="", help="why you agreed, in your words")
    p.add_argument("--how", default="cli", help="cli | onboard | agent | "
                                                "upgrade")
    p = nsub(ssub2, "revoke", help="withdraw it: back to rehearsing")
    # the same word as `grant --note`, because both lines land in the same
    # column of the same ledger; `--reason` belongs to refusals, which are a
    # different record with a different reader
    p.add_argument("--note", default="", help="why you are pulling it back")
    p = nsub(ssub2, "history", help="every agreement, oldest last")
    p.add_argument("--limit", type=int, default=40)
    sp2.set_defaults(func=cmd_consent)

    v("onboard", cmd_onboard, "apply the answers you collected in one call "
      "(containers, persona, goal, caps, dry run, consent), then report what "
      "is still missing",
      (("--url", {"action": "append", "help": "a container to patrol (repeat "
                                              "as needed)"}),),
      (("--kind", {"default": "", "help": "group | page | profile"}),),
      (("--risk", {"default": "normal", "choices": ("normal", "high")}),),
      (("--note", {"default": "", "help": "what this container is, for your "
                                          "own future self"}),),
      (("--persona", {"default": "", "help": "activate a preset now (@PROG@ "
                                             "persona list)"}),),
      (("--goal", {"default": ""}),),
      (("--set", {"action": "append", "help": "key=value, any config knob "
                                              "(repeatable)"}),),
      (("--retention", {"default": "", "help": "events_days=30,audit_days=60"}),),
      (("--dry-run", {"dest": "dry_run", "action": "store_true", "help": "keep "
                                                                        "the "
                                                                        "deploy"
                                                                        "ment "
                                                                        "on "
                                                                        "the "
                                                                        "tool"
                                                                        "-wide "
                                                                        "rehearsal"}),),
      (("--live", {"action": "store_true", "help": "turn the dry run off at "
                                                   "the config layer"}),),
      (("--consent", {"default": "", "help": "grant consent in the same call; "
                                             "the value is your note about "
                                             "what you read"}),),
      (("--prune", {"action": "store_true", "help": "run the retention sweeps "
                                                    "now instead of waiting "
                                                    "for the round"}),))
