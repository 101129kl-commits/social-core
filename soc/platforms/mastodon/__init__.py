"""Mastodon skeleton pack — the M4 proof that a third platform is a new pack.

This is a *conformance skeleton*, not a live integration. It declares the
things the engine has no vocabulary of its own for (containers, the words a
prompt uses, the purpose names a config may bind, and the voice it speaks),
and nothing else. There is no reader, no writer, no account and no network
call: those would be a different milestone, and pretending otherwise is how a
skeleton becomes a green light for a site nobody has tested.

What adding this file changes in the core: nothing. The registry already had
an entry for a spec string, and the engine already asked the manifest for
each of these facts. `tests/test_mastodon_pack.py` checks both halves — that
the pack loads through the same door as Facebook and PTT, and that a
deployment on it can be scoped and patrolled offline with the fixture
providers. That is the whole claim M4 makes.

Container grammar (the pack's own, never guessed by the core):

    https://mastodon.social/@alice       -> acct/alice@mastodon.social
    @alice@mastodon.social               -> acct/alice@mastodon.social
    https://mastodon.social/tags/python  -> tag/python
    #python                              -> tag/python
    https://mastodon.social/             -> other/host:mastodon.social
    @alice                               -> other/alice   (no host: not a place)
    acct/alice@mastodon.social           -> itself        (fixed point)

An unknown shape becomes `other/...`, which `classify_container` says is not
addressable: `scope add` refuses it rather than filing a whole instance as
one container. That is ③'s law, applied here without a core edit.
"""
from urllib.parse import urlsplit

id = "mastodon"
display_name = "Mastodon (federated timeline)"

_ACCT, _TAG, _OTHER = "acct/", "tag/", "other/"
_PREFIXES = (_ACCT, _TAG, _OTHER)

CONTAINER_SAMPLES = (
    ("https://mastodon.social/@alice", "acct/alice@mastodon.social"),
    ("@alice@mastodon.social", "acct/alice@mastodon.social"),
    ("@Alice@Mastodon.Social", "acct/alice@mastodon.social"),
    ("acct/alice@mastodon.social", "acct/alice@mastodon.social"),
    ("https://mastodon.social/tags/Python", "tag/python"),
    ("#Python", "tag/python"),
    ("tag/python", "tag/python"),
    ("https://mastodon.social/", "other/host:mastodon.social"),
    ("@alice", "other/alice"),
    ("", ""),
)


def container_key(raw):
    """Normalise a target into this pack's container key ("" = nothing)."""
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.startswith(_PREFIXES):
        return s.lower()             # already a key; stay its own fixed point
    if "://" in s or s.startswith("www."):
        u = urlsplit(s if "://" in s else "https://" + s)
        host = (u.netloc or "").lower()
        for lead in ("www.", "m."):
            if host.startswith(lead):
                host = host[len(lead):]
                break
        segs = [p for p in (u.path or "").split("/") if p]
        if segs and segs[0].startswith("@") and len(segs) in (1, 2):
            return f"acct/{segs[0][1:].lower()}@{host or '?'}"
        if len(segs) == 2 and segs[0].lower() == "tags":
            return f"tag/{segs[1].lower()}"
        return f"other/host:{host or '?'}"
    if s.startswith("@") and "@" in s[1:]:
        user, _, host = s[1:].partition("@")
        return f"acct/{user.lower()}@{host.lower()}"
    if s.startswith("@"):
        return f"other/{s[1:].lower()}"
    if s.startswith("#"):
        return f"tag/{s[1:].lower()}"
    return f"other/{s.lower()}"


def classify_container(key):
    """Only an account or a hashtag is somewhere this pack can patrol."""
    k = str(key or "")
    if k.startswith(_ACCT):
        return {"kind": "account", "addressable": True}
    if k.startswith(_TAG):
        return {"kind": "tag", "addressable": True}
    return {"kind": "other", "addressable": False}


def container_samples():
    return CONTAINER_SAMPLES


def nouns():
    """The words a Mastodon prompt uses, instead of the default platform's."""
    return {"place": "時間軸", "comment": "回覆", "post": "嘟文",
            "send_past": "posted", "send_gerund": "posting"}


def bind_names():
    """This pack's own binding vocabulary, additive to the core's.

    `toot` is deliberately not a core purpose: writing `[write] toot = "fake"`
    must be legal *because this pack said so*, or the seam is not actually
    being tested.
    """
    return {"read": ("home",), "write": ("toot",)}


def doctor_checks(cfg):
    """One honest row: the pack loads, and it has no providers yet."""
    return [{"name": "skeleton pack",
             "ok": True,
             "detail": "pack loaded; no reader, writer or account is wired",
             "notes": ["M4 is a conformance skeleton, not a live integration"]}]


class Pack:
    """The manifest the engine reads. Every hook below is on the class, not
    merely beside it — `packs._check_shadowed_hooks` compares the two."""

    id = id
    display_name = display_name
    # No reader, no writer, no account: `tests/test_platform_layers.py` skips
    # the three-layer rule for a pack that declares itself a skeleton.
    skeleton = True
    # The skeleton speaks the neutral voice: it has no exit-code contract of
    # its own to claim, and the core must not invent one on its behalf.
    voice = "core"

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
        return container_samples()

    @staticmethod
    def nouns():
        return nouns()

    @staticmethod
    def bind_names():
        return bind_names()

    @staticmethod
    def doctor_checks(cfg):
        return doctor_checks(cfg)
