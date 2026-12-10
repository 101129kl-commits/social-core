"""Facebook pack — the platform this engine grew up on.

M0.1 parked the provider implementations here (browser + Graph API, exactly as
facebook shipped them). M0.2 ③ added the manifest below: the part the engine used to
invent on the platform's behalf — what a container *is* here, what its keys look
like, how a deep permalink collapses onto one, and where Facebook keeps its ids.
The rest (verbs and presentation, gate atoms, the person registry, pace classes,
pack doctor checks) arrives in M2; until then the core keeps calling the bound
providers by name through `soc.core.providers`.

`Pack` is the whole surface the core is allowed to use, and `soc/core/packs.py`
checks it at load time. Keep it that way: when the engine needs a new question
answered, the manifest grows a method here — the engine does not grow another
`if key.startswith("groups/")`. That is how a second platform stops being an
edit to the engine.
"""

import sys
from pathlib import Path

from . import containers as _containers

id = "facebook"
display_name = "Facebook (groups, Pages, profile)"

PACK_PATH = id

# The pack's own container law, as cases. `packs.resolve` runs them at load time
# (and `doctor` reports how many were verified), so a change to
# `containers.container_key` that breaks a shape someone depends on fails here
# rather than on the third `scope add` of the first live evening. Every line
# teaches something: the m. host, an already-normalised key, a Page vanity URL,
# a /pages/<Name>/<id> triple, profile.php, a bare numeric, a site *section*
# (never a container), the bare root, a bare handle, and the two cases that show
# why a PTT deployment must not borrow this pack's grammar.
CONTAINER_SAMPLES = (
    ("https://www.facebook.com/groups/1234567890/posts/1016/",
     "groups/1234567890"),
    ("https://m.facebook.com/groups/1234567890", "groups/1234567890"),
    ("groups/1234567890", "groups/1234567890"),
    ("https://www.facebook.com/maxfoodfun/posts/112233", "page/maxfoodfun"),
    ("https://www.facebook.com/pages/Foo/123456/intro", "pages/123456"),
    ("https://www.facebook.com/profile.php?id=987654", "profile/987654"),
    ("https://www.facebook.com/100012345678901", "profile/100012345678901"),
    ("https://www.facebook.com/feed", "other/feed"),
    ("https://www.facebook.com/", "home"),
    ("home", "home"),
    ("https://www.facebook.com/home", "other/home"),
    ("other/feed", "other/feed"),
    ("chen.xiaomei", "page/chen.xiaomei"),
    ("", ""),
    ("https://www.ptt.cc/bbs/Gossiping/M.1700000000.A12.html",
     "other/host:ptt.cc"),
    ("board/gossiping", "page/board"),
)

# D4 C1 (DEFERRED): a draft that names what it is — or refuses in boilerplate
# ("我是AI", "超出我的範圍", "建議去看醫生") — reads as a press release, not
# as the persona, and the old pipeline let it sail through on an `ai_auto`.
# The list is deliberately narrow (self-identification and refusal套話 only):
# a hit costs a `hold`, never a `block`, so a false positive is one human
# glance at a draft a person can rewrite or approve. Phrases are stored
# spaceless/lowercase; draft text is normalized the same way before matching,
# so "我是 AI" and "我是AI" are the same hit.
_AI_TELL_PHRASES = (
    "我是ai", "我是一個ai", "我就是ai", "身為ai", "身為一個ai",
    "作為ai", "作為一個ai", "ai助手", "人工智慧助手", "語言模型",
    "聊天機器人", "由ai生成", "ai生成", "chatgpt", "asanai",
    "languagemodel", "chatbot", "超出我的範圍", "我無法回答",
    "我沒辦法回答", "建議去看醫生", "去看醫生",
)


def _a_ai_tell(ctx):
    """True when the draft self-identifies as AI or refuses in boilerplate."""
    text = "".join(str(getattr(ctx, "draft_text", "") or "").lower().split())
    return any(p in text for p in _AI_TELL_PHRASES)


class Pack:
    """What the engine may ask Facebook. See `soc/core/packs.py` for the
    contract, the two load-time laws, and why an unknown platform is an error
    instead of a fallback."""

    id = id
    display_name = display_name
    # M0.2 ⑤: the accent this platform's output speaks. Stated rather than left
    # to a core default on purpose: if "Facebook answers in facebook's shape with rc
    # 0/1/2/5" lived in the core, that fact would be core knowledge about one
    # platform — the same shape ③ and ④ had to break for containers and for hard
    # rules. Here it is a property of the pack, validated against
    # `dialect.known()` when the pack loads, and `facebook status` prints who chose the
    # voice (this line, the config knob, the environment, or the flag).
    voice = "facebook"

    @staticmethod
    def container_key(raw):
        """Any FB target (URL, handle, numeric id, or an existing key) -> the
        one key the scope guard, the queue and the writers all agree on."""
        return _containers.container_key(raw)

    @staticmethod
    def container_prefixes():
        """The shapes this pack produces. The guard uses it as a fast "is this
        already a key?" test; it is not the definition of a container."""
        return _containers.KEY_PREFIXES

    @staticmethod
    def classify_container(key):
        """{"kind": group|profile|page|other, "addressable": bool} — see
        `containers.classify_container` for why both answers belong to the pack:
        `addressable` is what `scope add` may name at all, and `kind` decides
        which write path a work order is offered."""
        return _containers.classify_container(key)

    @staticmethod
    def permalink_ids(url):
        """(post_id, comment_id) out of Facebook's URL grammar, so the api
        writer can answer a notification without ever rendering a page."""
        return _containers.permalink_id(url)

    @staticmethod
    def container_samples():
        return CONTAINER_SAMPLES


    @staticmethod
    def bind_names():
        """Names this platform may bind in `[read]`/`[write]`.

        Facebook's is the vocabulary the core grew up with, declared here rather
        than hardcoded there. The union in `config.py` comes out identical, so no
        facebook deployment gains or loses a binding because of this move — and a test
        asserts the declared list still covers every name the core used to ship,
        so the copy cannot quietly shrink later.
        """
        return {"read": ("feed", "comments", "replies", "profile"),
                "write": ("comment", "reply", "post", "react", "page_comment",
                          "group_comment", "reply_comment", "group_post",
                          "page_post")}

    def text_limits():
        """Facebook's answer to "what will the site refuse as written" is an empty
        table, and the empty table is a decision rather than an oversight.

        A text limit is worth declaring when the number is small enough that the
        writer is likely to trip over it. On this platform it is not: a Page post
        allows tens of thousands of characters and a comment several thousand, while
        `[gate] max_draft_len` caps everything we produce at a couple of hundred
        (facebook's own judgement: a long AI essay is the bot tell, not just a risk). A
        limit declared here would therefore never fire — it would occupy a slot in
        `status`, get read by an agent as if it were the interesting constraint, and
        hide the fact that nothing on this platform refuses text for its length.

        What Facebook *does* refuse is about state rather than size: the post was
        deleted, we already replied, the comment is hidden by moderation, the session
        hit a checkpoint. Those answers belong to the writer at submit time, and to
        `unverified` when the read-back disagrees — not to a gate that only ever sees
        a string. `react`'s cap is a budget, so it lives in `[limits.send_caps]`
        (M0.2 ①) where the day's spending is kept, not in a text limit.

        So the honest table for this pack is an empty one. If Facebook starts
        rejecting text we wrote, the fix is to declare the number here — which is the
        point of the hook existing: the answer changes without touching the engine,
        and the engine never gets to claim it knows this on Facebook's behalf.
        """
        return {}

    @staticmethod
    def gate_atoms():
        """Facebook's own `hold`: D4 C1, the soft refusal that sails through.

        A hard refusal leaves `--reason` and a gate hold; a soft one («我是AI»,
        «建議去看醫生», «超出我的範圍») is an `ai_auto` the brain talked itself
        into, and it reads as a news release the moment it lands. This atom is
        a `hold`, not a `block`: the site will happily publish the sentence, so
        physics is not the reason to stop — a person is. The gate applies pack
        holds itself (`gate.apply_platform`), so declaring the atom is the
        whole wiring; a [[rule]] may also name `facebook.ai_tell` to hold on
        it under stricter local policy.
        """
        return [
            {"id": "ai_tell", "tier": "hold",
             "why": "the draft names what it is or refuses in boilerplate "
                    "('我是AI' / '超出我的範圍' / '建議去看醫生' style) — "
                    "the soft-refusal tell; rewrite it as the persona "
                    "would say it, without naming what you are",
             "check": _a_ai_tell,
             "fix": "rewrite it as the persona would say it, without "
                    "naming what you are"},
        ]

    def verb_login(app, a):
        """The interactive browser login, and what to say about its report.

        Moved verbatim from `soc/core/verbs_setup.py` (M2): same words, same
        exit code. The advice line is kept here because it names this
        platform's window - a person has to click in it.

        `--read` is Task A1, and it is a *profile* choice, not a second kind of
        login: mode A gives the read side its own persistent identity
        (`<identity>-read`), and the only way to fill it is one headed window
        opened on that directory. The core refuses the flag when the mode has
        no read profile (`verbs_setup.cmd_login`), so by the time this runs the
        plan is mode A and `read_profile` is resolved. Which profile exists and
        what counts as logged in is the core's answer too
        (`soc/core/account_mode.py`), so nothing here re-derives it.
        """
        from .browser import login as browser_login

        ctx = app.readers.ctx_for("browser")
        plan = dict((ctx.opts or {}).get("account_plan") or {})
        profile = plan.get("read_profile") if getattr(a, "read", False) else None
        # The window exists for a human: without a wait, `login()` checks the
        # page the instant it loads and closes the browser before anyone can
        # type a password. Ask only when a person is actually at a terminal —
        # pytest and scripted callers have no tty and keep the old
        # non-blocking behaviour.
        wait = input if (not a.headless and sys.stdin.isatty()) else None
        rep = browser_login(ctx, headed=not a.headless, profile=profile,
                            input_fn=wait)
        ok = bool(rep.get("logged_in"))
        lines = [f"profile: {rep['profile']}"
                 + (" (the read profile: the scraper's own browser identity)"
                    if profile else ""),
                 f"logged in: {ok} ({rep.get('url_after', '')})",
                 f"block text: {rep.get('block_text') or '(none)'}",
                 "" if ok else "still not logged in — run `facebook login` without "
                               "--headless and do it in a window"]
        return rep, lines, (0 if ok else 2)

    def verb_x_probe(app, a):
        """Measure locator liveness, and name the file that fixes it.

        Also verbatim (M2). The remedy sentence is a platform fact: it points
        at this platform's locator file and this platform's decoder document.
        """
        import json

        from .read.browser import probe

        ctx = app.readers.ctx_for("browser")
        rep, path = probe(app.cfg, ctx, a.url, a.out)
        counts = {k: v.get("count", -1) for k, v in rep["selectors"].items()
                  if v.get("configured")}
        zero = [k for k, n in counts.items() if n == 0]
        lines = [f"page after: {rep.get('page_url_after')} "
                 f"(logged_in={rep.get('logged_in')})",
                 "locator hit counts: " + json.dumps(counts,
                                                      ensure_ascii=False),
                 (f"these matched NOTHING (DOM drift or the wrong page type): "
                  f"{', '.join(zero)}\n  fix in config/selectors.toml — see "
                  f"docs/checkpoint_decoder.md for what FB was showing"
                  if zero else "every locator matched"),
                 f"report: {path}"]
        return rep, lines, 0

    def tool_verbs():
        """The two verbs this pack runs, end to end. See `packs.tool_verbs`.

        Plain functions, no `self` - like every other hook here, this class is
        a namespace the loader reads, not an object it instantiates. (A `self`
        here made the lookup raise, and the accessor's fallback turned a real
        verb into "this pack offers none". Same trap, second half: a method
        cannot see its own class body, so the siblings are taken through the
        class name - bare `verb_login` here is a NameError, which the accessor
        again would have swallowed.)
        """
        names = ("login", "x-probe")
        return {n: getattr(Pack, "verb_" + n.replace("-", "_"))
                for n in names}

    @staticmethod
    def account_modes():
        """A/C are this platform's: the scraper lives here and nowhere else."""
        return ("A", "C")

    @staticmethod
    def collect_phase(spec):
        """One mode C collect pass, run on the browser the core owns.

        Asked by `soc/core/packs.py::collect_phase` from the round in
        `soc/core/step.py`: the crawler, the engine options and `scraper.db`
        are this pack's, so the phase that runs them is too — the engine does
        not import them (that is how a second platform would stop being a
        manifest and become an edit to the engine).

        `spec` is the core's dict: `ctx` / `page` (its shared `BrowserSession`,
        which is why there is one Chromium per round, not two), `topics`
        (`{name: [query, ...]}`), `state_root`, `plan` (the resolved
        `AccountPlan`: mode, identity, `collected_by`), `started_at`,
        `cadence_s`, and `engine` (the offline seam: tests hand in a stub
        engine and Playwright is never touched).

        Returns the bookkeeping the round reports — where the DB and the JSONL
        went, and exactly how many rows the writer kept and refused — and
        raises when the pass failed, which the core records as a failed phase.
        Tempo, scope and consent are NOT decided here: they stayed in the core.
        """
        from soc.core.paths import platform_state

        from .read.scraper import collect as scrape_mod
        from .read.scraper.db_writer import default_db_path

        state_root = spec.get("state_root")
        if not state_root:
            raise ValueError("collect_phase needs the deployment's state root")
        topics = spec.get("topics") or {}
        out_dir = platform_state(state_root, id) / "scrape"
        db_path = default_db_path(state_root)
        res = scrape_mod.collect(spec.get("ctx"), spec.get("page"), topics,
                                 out_dir=out_dir, db_path=db_path,
                                 plan=spec.get("plan"),
                                 cadence_s=spec.get("cadence_s"),
                                 started_at=spec.get("started_at"),
                                 engine=spec.get("engine"))
        book = res.get("db") or {}
        # The writer's own accounting, copied: refusals included, so a round
        # that kept nothing says so instead of reporting peace.
        return {"db": str(db_path),
                "out_dir": str(res.get("out_dir") or out_dir),
                "posts": len(res.get("posts") or []),
                "groups": len(res.get("groups") or []),
                "rows_in": int(book.get("rows_in") or 0),
                "rows_kept": int(book.get("rows_kept") or 0),
                "rows_rejected": int(book.get("rows_rejected") or 0),
                "refusal_rate": float(book.get("refusal_rate") or 0.0),
                "reason_counts": dict(book.get("reason_counts") or {}),
                "run_id": int(book.get("run_id") or 0)}

    @staticmethod
    def discover_containers(spec):
        """Read this account's own groups and Pages from the logged-in browser.

        The verb `scope discover` asks; the core never imports this module to
        get here (`packs.discover_containers`). Nothing is added to scope
        without `--apply`: what the account already belongs to is evidence,
        not permission. `spec` carries the resolved AccountPlan (which profile
        and lock), the identity table, `headed`, and the bound pack.
        """
        from . import discover as discover_mod
        return discover_mod.discover(spec)

    def doctor_checks(cfg):
        """The one question Facebook asks the operator's `doctor` to answer.

        Selectors are this platform's private grammar: which box is the composer,
        which button submits, which node opens a comment box. Nothing in the core
        can know them, and until this hook existed the core pretended anyway - it
        imported `providers.browser` from inside `doctor.run()` and printed this
        row for every deployment, so (measured, not guessed) a PTT deployment
        listed `browser selectors: defaults, ok` and was told that its Facebook
        Playwright selectors were fine. A check that reads true about a machine
        with no browser in it is worse than no check: it spends the operator's
        attention on a platform they are not standing in.

        The judgement about severity belongs here too, and it is not neutral. The
        shipped defaults deliberately leave a few selectors empty - the measured
        Facebook permalink composer is already there, while guessing a placeholder
        button navigates away - and showing those as warnings made every fresh box
        look half-broken. So an unset default moved to notes (`doctor --verbose`
        prints them), while drift that would actually break a write still lands in
        problems. Both halves of that decision are Facebook's, which is the whole
        reason the row is declared rather than invented.
        """
        from .browser import merged_selectors
        from .browser import selectors_default as SD

        sel, unknown = merged_selectors(cfg.paths)
        problems, notes = SD.problems(sel)
        problems = list(problems)
        if unknown:
            problems.append(f"unknown selector keys in "
                            f"config/selectors.toml: {unknown} "
                            f"(typos do nothing at runtime)")
        return [{
            "name": "browser selectors",
            "ok": not problems and not unknown,
            "detail": ("defaults"
                       if not Path(cfg.paths.selectors).exists()
                       else "defaults + config/selectors.toml"),
            "problems": problems,
            "notes": notes,
        }]

    def nouns():
        """What a sentence on this platform has to call things.

        These are not decoration. The persona prompt tells an outside agent
        where it is standing - "you see a {post} (from {place})", "someone
        replied under your {comment}" - and a sentence built with the wrong
        nouns puts the writer in the wrong venue: a 粉絲團 is a Page, a 社團 is
        a Group, and neither exists on a BBS. The words are the ones facebook's
        prompts have always used, kept here so the engine can stop saying them
        on our behalf.
        """
        return {"place": "粉絲團/社團", "comment": "留言", "post": "貼文",
                "send_past": "clicked", "send_gerund": "clicking"}
