"""Platform packs: three jobs per platform, one registration per pack.

A pack owns ① ingest (what it reads and how), ② reply preparation (its prompt,
gate atoms, text limits, person registry) and ③ publishing (its action kinds,
pace class, capabilities, send). It also declares its knobs, its guarded knobs
(for consent), its doctor checks and the presentation it answers its agents
with (verbs + JSON envelope + rc table). Packs never touch each other's state;
the core never learns what a Playwright page, a Graph id or a Big5 byte is.

Registry: the entry-point group "soc.platforms", plus the built-in table and
the loader, which both live in `soc/core/packs.py` — core owns the resolution
order and the manifest law, so `import soc.platforms` stays a read of this
comment and never pulls a platform module (a pack may need playwright, or
PyPtt, or nothing at all).

`[platform] id` in the config selects which one a deployment talks to; one
identity = one login = one queue = one platform.
"""

# M0.1 shipped the engine (port of facebook v2.0.0). These are the milestones this
# tree is being built in -- see docs/PLAN-v3.md, kept here so `import soc` and
# the CLIs can say where the build is.
MILESTONES = {
    "M0.1": "port facebook into soc/core + packs, 59 offline checks green",
    "M0.2": "seams: per-kind caps, window wrap, container_key, 3-tier gate, "
            "CoreResult + dialect, config namespaces",
    "M1": "ptt pack: ingest -> work orders -> PyPtt writer with read-back",
    "M2": "facebook pack: providers, scope, notables, consent, persona",
    "M3": "shared layer: identities, consent index, cross-platform soft cap",
    "M4": "mastodon skeleton pack proves extensibility (conformance suite)",
    "M5": "skills + docs",
}
