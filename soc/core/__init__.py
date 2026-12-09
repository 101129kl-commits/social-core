"""The platform-neutral core: scout/round, work orders, gate, pacer, scope,
observation, scheduled briefings, consent. It contains no model and no platform
knowledge.

The engine never calls an LLM: every judgement arrives from outside as an
answer to a work order, and every action leaves through the paced queue.
See docs/PLAN-v3.md (and docs/PROTOCOL.md for the inherited contract).
"""

__version__ = "3.0.0.dev0"
