"""The `fake` + `file_import` providers: scripted stand-ins for a real platform.

They are a pack (not core) on purpose: the whole suite runs offline through
them, and a platform pack that cannot be simulated cannot be trusted. They
ship the same interfaces a real platform must ship, which is what makes the
conformance suite (M4) meaningful.

M0.2 ③ gave the pack its own container vocabulary, which is the smallest
possible honest one: **a container is whatever the fixture row names it as**.
The fake platform is not a website, so it does not parse URLs into containers —
it refuses to invent a shape. That choice is the point: it proves the core has
no Facebook prefixes left in it, because these keys (`board/gossiping`,
`thread/99`) would have come out as `page/board` and `page/thread` while the
engine owned the grammar.

    board/gossiping            passes through, and `scope add` files it as kind
                               "board" — which is what a PTT-shaped pack does
    thread/1234                same, kind "thread"
    gossiping                  a bare word becomes other/gossiping, and
                               `scope add` refuses it: a fake deployment names
                               containers the way its fixtures do
    https://anything/x         other/host:<host> — a URL in a fixture row is
                               visible junk, not a container to guess at
"""

from urllib.parse import urlsplit

id = "fake"
display_name = "Scripted fixture platform (tests, dry deployments)"

# The only prefix this pack invents for itself. `container_prefixes()` is what
# the guard uses to spot an already-normalised key, so it has to list a shape;
# the pack's real rule ("whatever the row names") cannot be expressed as a
# prefix list, and that is fine — the guard falls through to container_key(),
# which passes an opaque key through unchanged.
_PREFIXES = ("other/",)

CONTAINER_SAMPLES = (
    ("board/gossiping", "board/gossiping"),
    ("thread/1234", "thread/1234"),
    ("groups/1234567890", "groups/1234567890"),
    ("gossiping", "other/gossiping"),
    ("https://www.ptt.cc/bbs/Gossiping/M.1700000000.A12.html",
     "other/host:ptt.cc"),
    ("", ""),
)


def container_key(raw):
    """A fixture platform's container is whatever its rows already name."""
    if not raw:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    if "://" in s:
        # the one thing worth extracting from a URL here is which host it came
        # from: silently turning a URL into a "container" is how a fixture
        # mistake looks like a scope problem three verbs later
        host = (urlsplit(s).netloc or "").lower()
        for pref in ("www.", "m."):
            if host.startswith(pref):
                host = host[len(pref):]
                break
        return f"other/host:{host or '?'}"
    if "/" in s:
        return s                      # opaque, and its own fixed point
    return f"other/{s}"


def classify_container(key):
    """kind = the namespace the row chose (`board/gossiping` -> "board"), which
    is what the work order carries to the agent as `container_kind`; the core
    never interprets it."""
    k = str(key or "")
    if not k or "/" not in k or k.startswith("other/"):
        return {"kind": "other", "addressable": False}
    return {"kind": k.split("/", 1)[0], "addressable": True}


class Pack:
    """The manifest the engine reads. Deliberately tiny: a platform can be
    simulated before it can be automated, and a pack that ships nothing but a
    vocabulary is already enough to prove the core does not own one."""

    id = id
    display_name = display_name
    # A scripted fixture, not a live site: the three-layer rule (read / write /
    # process) applies to real platforms, and `tests/test_platform_layers.py`
    # exempts a pack that says so out loud rather than by omission.
    fixture = True
    # M0.2 ⑤: the fake platform speaks PTT's accent, because its whole vocabulary
    # already is PTT's — `board/<slug>`, the PTT fixtures the port carried over —
    # and because it is the only place PTT's envelope and its rc numbers (3 for a
    # degraded site, 4 for a bad argument, 1-plus-next_action for a spent
    # allowance) can be tested offline. M1's real PTT pack will speak the same
    # voice; declaring it here means that contract is already under test before an
    # account, a password and a 2FA code are in the picture.
    voice = "ptt"

    @staticmethod
    def container_key(raw):
        return container_key(raw)

    @staticmethod
    def container_prefixes():
        return _PREFIXES

    @staticmethod
    def classify_container(key):
        return classify_container(key)

    @staticmethod
    def container_samples():
        return CONTAINER_SAMPLES

    @staticmethod
    def text_limits():
        """The fixture platform declares a text limit. What it is for is worth
        saying out loud, because it looks like realism and isn't: the fake
        platform has no site behind it, so nothing here would ever refuse a draft
        on its own.

        It exists for the same reason the fake providers exist — **the block tier
        has to be testable offline**. `block` is a tier only a pack can create, so
        without a pack that declares a limit here, every assertion about "a
        refusal never discards the event" and "a forced send leaves a trace" would
        have to be written against PTT, which the suite cannot touch at all (an
        account, and a human standing at a 2FA prompt). Same argument as the fake
        writer: a platform you cannot simulate is a platform whose rules you can
        only test in the field.

        The number sits far above anything the harness ever drafts — `[gate]
        max_draft_len` is 60 there — so this cannot interrupt an existing test by
        accident. A test that wants a block sets its own pack with its own limit;
        that is what the 42-Big5-byte case in tests/test_gate_block.py does.

        ⑥ found that this function had been written at module level next to the
        manifest class rather than on it, so the engine — which asks the manifest —
        never saw it, and every test stayed green because each one registered its
        own fixture pack. `packs._check_shadowed_hooks` is the law that stops that
        happening to the next ability somebody "adds" to a pack.
        """
        return {"default": {"max_chars": 1000}}

    @staticmethod
    def knobs():
        """The fixture platform's own dials, in `[fake]` (M0.2 ⑥).

        Two reasons, and the second is the load-bearing one.

        One: a platform has settings the core cannot invent. A push gap and a
        category-prefix rule are facts about a site, like its byte limit was (④);
        putting them in `[limits]` would hand the core one platform's vocabulary
        again, which is ③'s whole argument in a new place.

        Two: this is the **offline proof that every door reaches a knob the core
        has never heard of** — `find_path`, `allowed`, `explain`, `set`, `show`,
        type validation, the consent snapshot for the guarded one, `doctor`, and
        the fact that writing `[fake] ...` in a config file is not reported as a
        top-level typo. `tests/test_pack_knobs.py` drives all of it. M1's real
        `[ptt]` section and M4's mastodon skeleton will look exactly like this,
        which is the point: the seam is exercised by a pack the core has no
        opinion about.

        The pair covers both consent branches. `min_push_gap_s` is guarded because
        moving it changes when something irreversible is allowed to leave;
        `require_board_prefix` is not, because nothing has ever gone out because of
        it — it only changes what the writer is asked to fix. A pack that marked
        every dial guarded would train an operator to grant blindly, which is
        worse than having no gate at all.
        """
        from ...core.knobs import BOOL, SECONDS, pack_knob
        rows = [
            pack_knob("fake", "min_push_gap_s", SECONDS,
                      "the shortest gap between two irreversible pushes on this "
                      "platform. Not [limits.median_gap_s]: this one is a site rule "
                      "about what the platform tolerates, not a pacing preference "
                      "about how human our sends look, and only the pack has met "
                      "the platform. Guarded, because changing it changes when a "
                      "push is allowed to leave and never come back",
                      guarded=True, unit="seconds", default=30,
                      source="soc/platforms/fake/__init__.py"),
            pack_knob("fake", "require_board_prefix", BOOL,
                      "whether a reply has to start with this platform's category "
                      "prefix before the site will take it. Off by default so an "
                      "offline rehearsal does not refuse every draft; the pack's "
                      "own gate atom reads it when it is on. Not guarded: this dial "
                      "never puts anything on the wire, it only changes what the "
                      "writer is asked to fix",
                      guarded=False, default=False,
                      source="soc/platforms/fake/__init__.py"),
        ]
        out = {}
        for (sect, key), entry in rows:
            out.setdefault(sect, {})[key] = entry
        return out
