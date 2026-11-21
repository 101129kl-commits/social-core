"""Facebook pack — the platform this engine grew up on.

M0.1 parked the provider implementations here (browser + Graph API, exactly as
fb2 shipped them). M0.2 ③ added the manifest below: the part the engine used to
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


class Pack:
    """What the engine may ask Facebook. See `soc/core/packs.py` for the
    contract, the two load-time laws, and why an unknown platform is an error
    instead of a fallback."""

    id = id
    display_name = display_name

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
