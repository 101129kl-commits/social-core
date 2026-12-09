"""social-core: a platform-neutral engagement core plus platform packs.

One distribution holds the deterministic engine (queue, pacer, budgets,
windows, gate, consent, work orders, observation) and N platform packs. Each
platform does three jobs and only three: ingest content, prepare replies
through work orders (the brain lives outside the tool), and send replies back
through the paced queue. State is isolated per platform, with one small shared
ledger for identity, consent grants and the cross-platform daily total.

The first cut is a port of facebook v2.0.0 (docs/PLAN-v3.md); PTT lands in M1.
See docs/DEFERRED-NEXT-ROUND.md for what this round deliberately left out.
"""

__version__ = "3.0.0.dev0"
