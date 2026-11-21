"""Vendored, proven core of fb-tools (copied, not imported).

These modules were unit-tested against the anti-detection research
(`../fb-tools/facebook-bot-detection-research.md` upstream) and are kept as
-is on purpose: their behaviour is the acceptance baseline for fb-tools-2.
  humanizer : clean -> validate -> dedup text pipeline
  pacing    : log-normal gaps, active windows, daily/hourly budgets
  queue     : SQLite action queue + drain runner (status machine)
  audit     : append-only jsonl + send-interval coefficient of variation
"""
